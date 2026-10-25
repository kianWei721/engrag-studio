"""仅供显式执行的一次真实ASGI探针，不注册生产调试接口。"""

import asyncio
import json
import secrets
import time

import httpx
from chat_asgi import CountingModel, create_chat_test_app
from pydantic import SecretStr

from engrag.adapters.chat.ollama import OllamaChatModel
from engrag.core.config import PROJECT_ROOT, Settings


async def main() -> None:
    directory = PROJECT_ROOT / ".cache/test-results/b05-a-asgi"
    path = directory / "real-output.json"
    if path.exists():
        raise RuntimeError("已有真实探针结果，拒绝覆盖和自动重复推理")
    manifest = json.loads(
        (PROJECT_ROOT / ".cache/test-results/ollama-model.json").read_text(encoding="utf-8")
    )
    token = secrets.token_urlsafe(32)
    settings = Settings(
        access_token=SecretStr(token),
        llm_mode="ollama",
        ollama_url="http://engrag-ollama:11434",
        ollama_model_digest=manifest["model_info"]["digest"],
        llm_context_tokens=2048,
        llm_max_output_tokens=64,
        llm_timeout_seconds=90,
        llm_max_calls=1,
    )
    network_requests: list[dict] = []

    async def record_request(request: httpx.Request) -> None:
        # 只存供应商请求类型与预算，不记录令牌、私有提示或HTTP首部。
        record = {"method": request.method, "path": request.url.path}
        if request.url.path == "/api/chat":
            payload = json.loads(request.content)
            record["options"] = payload["options"]
            record["stream"] = payload["stream"]
        network_requests.append(record)

    transport_client = httpx.AsyncClient(
        base_url=str(settings.ollama_url),
        timeout=90,
        trust_env=False,
        follow_redirects=False,
        event_hooks={"request": [record_request]},
    )
    adapter = OllamaChatModel(settings, transport_client)
    counted = CountingModel(adapter)
    app = create_chat_test_app(settings, counted)
    report = {
        "status": "running",
        "kind": "real_fastapi_asgi_ollama",
        "is_mock": False,
        "lifespan_started": False,
        "authentication": [],
        "network_requests": network_requests,
    }
    started = time.perf_counter()
    request_body = {"prompt": "Return the code ASGI-17 and set ready to true."}
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://asgi.test"
        ) as api:
            for label, headers in (
                ("missing", {}),
                ("wrong", {"Authorization": f"Bearer {secrets.token_urlsafe(32)}"}),
            ):
                response = await api.post("/api/v1/_test/chat", headers=headers, json=request_body)
                evidence = {
                    "case": label,
                    "status": response.status_code,
                    "route_calls": app.state.chat_route_calls,
                    "adapter_chat_calls": counted.chat_calls,
                    "http_requests": len(network_requests),
                    "inference_requests": sum(r["path"] == "/api/chat" for r in network_requests),
                }
                report["authentication"].append(evidence)
                assert response.status_code == 401
                assert (
                    app.state.chat_route_calls == counted.chat_calls == len(network_requests) == 0
                )
            # 查询加载列表不产生推理；实际模型只能是已批准的单一模型。
            loaded_before = await adapter._json("GET", "/api/ps")
            assert len(loaded_before.get("models", [])) <= 1
            assert all(
                m.get("name") == settings.ollama_model for m in loaded_before.get("models", [])
            )
            report["loaded_before"] = loaded_before
            request_started = time.perf_counter()
            response = await api.post(
                "/api/v1/_test/chat",
                headers={"Authorization": f"Bearer {token}"},
                json=request_body,
            )
            report["request_elapsed_ms"] = (time.perf_counter() - request_started) * 1000
            report["request"] = {"path": "/api/v1/_test/chat", "body": request_body}
            report["http_status"] = response.status_code
            report["response"] = response.json()
            assert response.status_code == 200
            body = response.json()
            assert body["payload"] == {"code": "ASGI-17", "ready": True}
            assert body["model_info"]["is_mock"] is False
            assert body["model_info"]["digest"] == settings.ollama_model_digest
            assert body["usage"]["prompt_eval_count"] > 0 and body["usage"]["eval_count"] > 0
            assert body["trace_id"] == response.headers["x-trace-id"]
            assert app.state.chat_route_calls == counted.chat_calls == 1
            assert sum(r["path"] == "/api/chat" for r in network_requests) == 1
            loaded_after = await adapter._json("GET", "/api/ps")
            assert len(loaded_after.get("models", [])) == 1
            runtime = loaded_after["models"][0]
            assert runtime["name"] == settings.ollama_model
            assert runtime["context_length"] == 2048 and runtime["size_vram"] == 0
            report["loaded_after"] = loaded_after
            report["adapter_chat_calls"] = counted.chat_calls
            report["route_calls"] = app.state.chat_route_calls
            report["status"] = "passed"
    except BaseException as error:
        report.update(status="failed", error_type=type(error).__name__)
        raise
    finally:
        await counted.close()
        report["elapsed_ms"] = (time.perf_counter() - started) * 1000
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"status": report["status"], "elapsed_ms": report["elapsed_ms"]}))


if __name__ == "__main__":
    asyncio.run(main())
