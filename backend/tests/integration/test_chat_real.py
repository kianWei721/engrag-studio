"""真实Linux容器到Ollama的结构化输出检查；缺失依赖时失败而非伪通过。"""

import asyncio
import json
import os
from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel, ConfigDict

from engrag.adapters.chat.ollama import OllamaChatModel
from engrag.core.config import Settings


@pytest.mark.llm
def test_real_ollama_identity_structured_output_and_usage():
    class Probe(BaseModel):
        model_config = ConfigDict(extra="forbid")
        answer: str
        citation_ids: list[str]

    report = {"status": "running", "kind": "real_ollama_from_linux_container"}
    path = Path(__file__).resolve().parents[3] / ".cache/test-results/b05-a-ollama.json"

    async def exercise():
        settings = Settings(
            ollama_url=os.environ["ENGRAG_TEST_OLLAMA_URL"],
            ollama_model_digest=os.environ["ENGRAG_TEST_OLLAMA_DIGEST"],
            llm_timeout_seconds=180,
        )
        model = OllamaChatModel(settings)
        try:
            async with httpx.AsyncClient(
                base_url=str(settings.ollama_url), timeout=120, trust_env=False
            ) as raw_client:
                rejected = await raw_client.post(
                    "/api/chat",
                    json={
                        "model": settings.ollama_model,
                        "messages": [{"role": "user", "content": "test " * 3000}],
                        "stream": False,
                        "think": False,
                        "truncate": False,
                        "shift": False,
                        "options": {"num_ctx": 512, "num_predict": 8, "num_thread": 2},
                    },
                )
                assert rejected.status_code == 400, "服务端未明确拒绝超窗输入"
                assert "context" in rejected.json().get("error", "").lower()
                report["over_context_http_status"] = rejected.status_code
                report["over_context_error"] = rejected.json()["error"]
            result = await model.chat(
                [
                    {
                        "role": "system",
                        "content": (
                            "Return only JSON. Use only the supplied fact and cite C1. "
                            "Fact C1: The project code is STUDIO-17."
                        ),
                    },
                    {"role": "user", "content": "What is the project code?"},
                ],
                Probe.model_json_schema(),
            )
            parsed = Probe.model_validate(result.payload)
            assert "STUDIO-17" in parsed.answer and parsed.citation_ids == ["C1"]
            assert result.model_info["is_mock"] is False
            assert result.usage["prompt_eval_count"] > 0 and result.usage["eval_count"] > 0
            async with httpx.AsyncClient(
                base_url=str(settings.ollama_url), timeout=5, trust_env=False
            ) as client:
                state = (await client.get("/api/ps")).json()
            report.update(
                status="passed",
                output=result.payload,
                model_info=result.model_info,
                usage=result.usage,
                elapsed_ms=result.elapsed_ms,
                runtime_models=state,
            )
        finally:
            await model.close()

    try:
        asyncio.run(exercise())
    except BaseException as error:
        report.update(status="failed", error_type=type(error).__name__)
        raise
    finally:
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
