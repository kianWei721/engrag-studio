"""ASGI小范围契约测试：所有模型HTTP均为替身，不启动完整应用生命周期。"""

import asyncio
import json
import os
import secrets
import sys
from collections import Counter
from collections.abc import Generator
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from engrag.adapters.chat.ollama import OllamaChatModel
from engrag.core.config import PROJECT_ROOT, Settings

# 支持脚本和pytest共用测试入口，路径仅在当前测试进程有效。
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "support"))
from chat_asgi import CHAT_TEST_PATH, CountingModel, ProbeOutput, create_chat_test_app  # noqa: E402

DIGEST = "a" * 64
PROMPT = "Return the code ASGI-17 and set ready to true."


@pytest.fixture(scope="module")
def report_rows() -> Generator[list[dict], None, None]:
    rows: list[dict] = []
    yield rows
    configured = os.environ.get("ENGRAG_TEST_CHAT_ASGI_REPORT")
    if configured:
        path = Path(configured).resolve()
        if not path.is_relative_to(PROJECT_ROOT / ".cache"):
            raise ValueError("测试报告必须位于项目.cache目录")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"kind": "mock_http_asgi", "cases": rows}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


def exercise(auth: str, failure: str | None = None) -> dict:
    async def run() -> dict:
        token = secrets.token_urlsafe(32)
        counts: Counter[str] = Counter()

        def handler(request: httpx.Request) -> httpx.Response:
            counts[request.url.path] += 1
            if request.url.path == "/api/version":
                return httpx.Response(200, json={"version": "0.40.10"})
            if request.url.path == "/api/tags":
                return httpx.Response(
                    200, json={"models": [{"name": "qwen3:1.7b", "digest": DIGEST}]}
                )
            if request.url.path == "/api/show":
                return httpx.Response(
                    200,
                    json={
                        "details": {"parameter_size": "test", "quantization_level": "Q4_K_M"},
                        "model_info": {
                            "general.architecture": "qwen3",
                            "qwen3.context_length": 40960,
                        },
                        "template": "test",
                        "parameters": "test",
                    },
                )
            assert request.url.path == "/api/chat"
            sent = json.loads(request.content)
            assert sent["options"]["num_ctx"] == 2048
            assert sent["options"]["num_predict"] == 64
            assert sent["format"] == ProbeOutput.model_json_schema()
            assert sent["stream"] is False and sent["think"] is False
            if failure == "unavailable":
                raise httpx.ConnectError("private-error-text", request=request)
            if failure == "timeout":
                raise httpx.ReadTimeout("private-error-text", request=request)
            content = '{"code":"ASGI-17","ready":true}'
            if failure == "invalid_json":
                content = "private-error-text: not json"
            if failure == "schema":
                content = '{"code":"ASGI-17","ready":"true"}'
            return httpx.Response(
                200,
                json={
                    "model": "qwen3:1.7b",
                    "done": True,
                    "done_reason": "stop",
                    "message": {"role": "assistant", "content": content},
                    "prompt_eval_count": 20,
                    "eval_count": 8,
                },
            )

        settings = Settings(
            access_token=SecretStr(token),
            llm_mode="ollama",
            ollama_model_digest=DIGEST,
            llm_context_tokens=2048,
            llm_max_output_tokens=64,
            llm_max_calls=1,
        )
        upstream = httpx.AsyncClient(
            base_url="http://localhost", transport=httpx.MockTransport(handler)
        )
        model = CountingModel(OllamaChatModel(settings, upstream))
        app = create_chat_test_app(settings, model)
        headers = {}
        if auth == "wrong":
            headers["Authorization"] = f"Bearer {secrets.token_urlsafe(32)}"
        elif auth == "valid":
            headers["Authorization"] = f"Bearer {token}"
        try:
            # ASGITransport不运行lifespan，避免初始化数据库、Qdrant和Embedding。
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://asgi-test"
            ) as client:
                response = await client.post(
                    CHAT_TEST_PATH, headers=headers, json={"prompt": PROMPT}
                )
            body = response.json()
            assert token not in response.text and "private-error-text" not in response.text
            return {
                "auth": auth,
                "failure": failure,
                "http_status": response.status_code,
                "body": body,
                "route_calls": app.state.chat_route_calls,
                "adapter_chat_calls": model.chat_calls,
                "adapter_identity_calls": model.identity_calls,
                "upstream_http_calls": sum(counts.values()),
                "upstream_chat_calls": counts["/api/chat"],
                "upstream_paths": dict(counts),
                "trace_id_header": response.headers["x-trace-id"],
                "is_real_model_run": False,
            }
        finally:
            await model.close()

    return asyncio.run(run())


@pytest.mark.parametrize("auth", ["missing", "wrong"])
def test_unauthorized_requests_never_enter_adapter_or_upstream(
    auth: str, report_rows: list
) -> None:
    result = exercise(auth)
    report_rows.append(result)
    assert result["http_status"] == 401
    assert result["body"]["error"]["code"] == "UNAUTHORIZED"
    assert result["route_calls"] == 0
    assert result["adapter_chat_calls"] == 0
    assert result["adapter_identity_calls"] == 0
    assert result["upstream_http_calls"] == 0
    assert result["upstream_chat_calls"] == 0


def test_valid_token_calls_formal_adapter_once_and_returns_validated_schema(
    report_rows: list,
) -> None:
    result = exercise("valid")
    report_rows.append(result)
    assert result["http_status"] == 200
    assert result["body"]["payload"] == {"code": "ASGI-17", "ready": True}
    assert result["route_calls"] == result["adapter_chat_calls"] == 1
    assert result["upstream_chat_calls"] == 1
    assert result["upstream_http_calls"] == 7
    assert result["body"]["trace_id"] == result["trace_id_header"]
    assert result["body"]["usage"]["prompt_eval_count"] == 20


@pytest.mark.parametrize(
    "failure,status,code",
    [
        ("unavailable", 503, "OLLAMA_UNAVAILABLE"),
        ("timeout", 504, "OLLAMA_TIMEOUT"),
        ("invalid_json", 502, "MODEL_OUTPUT_INVALID"),
        ("schema", 502, "MODEL_SCHEMA_INVALID"),
    ],
)
def test_model_errors_remain_explicit_without_retry_or_fallback(
    failure: str, status: int, code: str, report_rows: list
) -> None:
    result = exercise("valid", failure)
    report_rows.append(result)
    assert result["http_status"] == status
    assert set(result["body"]) == {"error"}
    assert result["body"]["error"]["code"] == code
    assert result["body"]["error"]["trace_id"] == result["trace_id_header"]
    assert result["route_calls"] == result["adapter_chat_calls"] == 1
    assert result["upstream_chat_calls"] == 1
