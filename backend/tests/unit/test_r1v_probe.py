"""R1-V入口的确定性检查；MockTransport不验证真实Ollama或模型效果。"""

import asyncio
import base64
import hashlib
import json
import sys
from pathlib import Path

import httpx
import pytest

# 只在当前测试进程加入项目支持脚本目录。
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "support"))
from r1v_probe import (  # noqa: E402
    CASES,
    TEXT,
    fixture_evidence,
    inspect_output,
    offline_preflight,
    reserve_case,
    run_case,
)

DIGEST = "a" * 64
IDENTITY = {"digest": DIGEST, "system_utf8_bytes": 0}
ANSWER = {"status": "answered", "answer": "BLUE-17", "citation_ids": ["C1"]}


def provider(payload, **overrides):
    return {
        "model": "qwen3:1.7b",
        "done": True,
        "done_reason": "stop",
        "message": {"role": "assistant", "content": json.dumps(payload)},
        "prompt_eval_count": 100,
        "eval_count": 20,
        **overrides,
    }


def mock_handler(payload, requests, *, checkpoint=None, partial=False):
    def handle(request):
        path = request.url.path
        requests.append(path)
        assert "authorization" not in request.headers
        if path == "/api/version":
            return httpx.Response(200, json={"version": "0.40.10"})
        if path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen3:1.7b", "digest": DIGEST}]})
        if path == "/api/show":
            return httpx.Response(
                200,
                json={
                    "details": {"parameter_size": "2.0B", "quantization_level": "Q4_K_M"},
                    "model_info": {"general.architecture": "qwen3", "qwen3.context_length": 40960},
                    "template": "fixture",
                    "system": "",
                    "parameters": "fixture",
                },
            )
        if path == "/api/ps":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {
                            "name": "qwen3:1.7b",
                            "size_vram": 0,
                            "context_length": 2048,
                        }
                    ]
                },
            )
        assert path == "/api/chat"
        if checkpoint is not None:
            saved = json.loads(checkpoint.read_text(encoding="utf-8"))
            assert saved["provider"][0]["request_prepared"] is True
            assert saved["provider"][0]["response"] is None
        if partial:
            return httpx.Response(200, stream=BrokenStream())
        return httpx.Response(200, json=provider(payload))

    return handle


class BrokenStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b'{"message":'
        raise httpx.ReadError("simulated disconnect")

    async def aclose(self):
        pass


def test_stable_public_fixture_has_correct_full_source_ranges_and_hashes():
    first, second = fixture_evidence(), fixture_evidence()
    assert first == second
    assert first.text == TEXT == "The release marker is BLUE-17."
    assert first.position.end_char == len(TEXT)
    assert first.position.end_byte == len(TEXT.encode())
    assert first.chunk_sha256 == first.source_sha256 == hashlib.sha256(TEXT.encode()).hexdigest()


def test_invalid_refusal_is_not_normalized_into_valid_schema():
    payload = {"status": "insufficient_evidence", "citation_ids": ["C1"]}
    checked = inspect_output(provider(payload), fixture_evidence())
    assert checked["json_parse_valid"] is True
    assert checked["pydantic_valid"] is False
    assert checked["parsed_output"] == payload
    assert checked["citation_membership_valid"] is None


def test_unknown_id_is_schema_valid_but_membership_invalid():
    payload = {**ANSWER, "citation_ids": ["C999"]}
    checked = inspect_output(provider(payload), fixture_evidence())
    assert checked["pydantic_valid"] is True
    assert checked["citation_membership_valid"] is False
    assert checked["citation_builder_error"] == "MODEL_CITATION_INVALID"


@pytest.mark.parametrize(
    "raw", [None, {}, {"message": "wrong shape"}, {"message": {"content": "{"}}]
)
def test_malformed_raw_output_still_produces_inspection_record(raw):
    checked = inspect_output(raw, fixture_evidence())
    assert checked["pydantic_valid"] is None
    assert checked["citation_membership_valid"] is None


@pytest.mark.parametrize("existing", ["started", "result.json"])
def test_started_or_result_marker_prevents_second_attempt(tmp_path, existing):
    folder = tmp_path / "V01"
    folder.mkdir()
    path = folder / existing
    path.write_text("original", encoding="utf-8")
    with pytest.raises(FileExistsError):
        reserve_case(tmp_path, "V01")
    assert path.read_text(encoding="utf-8") == "original"


def test_exclusive_started_marker_is_kept_even_without_result(tmp_path):
    result = reserve_case(tmp_path, "V02")
    assert (result / "started").read_text() == "V02"
    with pytest.raises(FileExistsError):
        reserve_case(tmp_path, "V02")


def test_preflight_uses_unmodified_production_prompt_and_schema_for_all_four_cases():
    from engrag.modules.rag.schemas import answer_schema
    from engrag.modules.rag.service import SYSTEM, messages_for

    before = SYSTEM
    result = offline_preflight(IDENTITY)
    assert result["status"] == "passed" and result["schema"] == answer_schema()
    assert result["system_sha256"] == hashlib.sha256(SYSTEM.encode()).hexdigest()
    assert len(result["cases"]) == 4
    for row in result["cases"]:
        assert row["fits"] and row["admission_bytes"] + row["output_budget"] <= 2048
        assert messages_for(CASES[row["case"]], (fixture_evidence(),))[0]["content"] == before


@pytest.mark.parametrize(
    "case_id,payload,status,schema_valid,membership",
    [
        ("V01", ANSWER, 200, True, True),
        ("V02", {"status": "insufficient_evidence"}, 200, True, None),
        ("V03", {"status": "insufficient_evidence", "citation_ids": ["C1"]}, 502, False, None),
        ("V04", {**ANSWER, "citation_ids": ["C999"]}, 502, True, False),
    ],
)
def test_formal_asgi_pipeline_records_each_contract_outcome_without_retry(
    tmp_path,
    case_id,
    payload,
    status,
    schema_valid,
    membership,
):
    from engrag.modules.rag.schemas import answer_schema
    from engrag.modules.rag.service import SYSTEM

    requests = []
    checkpoint = tmp_path / case_id / "provider-checkpoint.json"
    transport = httpx.MockTransport(mock_handler(payload, requests, checkpoint=checkpoint))
    report = asyncio.run(run_case(case_id, tmp_path, transport=transport, identity=IDENTITY))
    assert report["status"] == "observed" and report["is_mock"] is True
    assert report["http_status"] == status
    assert report["output_checks"]["pydantic_valid"] is schema_valid
    assert report["output_checks"]["citation_membership_valid"] is membership
    assert (
        report["adapter_chat_calls"]
        == report["provider_chat_requests"]
        == requests.count("/api/chat")
        == 1
    )
    assert report["retrieval_calls"] == report["snapshot_capture_calls"] == 1
    assert report["final_validation_calls"] == (1 if status == 200 else 0)
    captured = report["provider"][0]
    assert captured["request"]["format"] == answer_schema()
    assert captured["request"]["messages"][0]["content"] == SYSTEM
    assert json.loads(base64.b64decode(captured["raw_base64"])) == provider(payload)
    assert report["automatic_retries"] == 0
    assert not report["lifespan_started"] and not report["database_started"]
    assert not report["embedding_started"] and not report["qdrant_started"]
    assert (
        json.loads((tmp_path / case_id / "result.json").read_text(encoding="utf-8"))["http_status"]
        == status
    )
    with pytest.raises(FileExistsError):
        asyncio.run(run_case(case_id, tmp_path, transport=transport, identity=IDENTITY))
    assert requests.count("/api/chat") == 1


def test_partial_provider_response_is_preserved_after_api_failure(tmp_path):
    requests = []
    report = asyncio.run(
        run_case(
            "V01",
            tmp_path,
            identity=IDENTITY,
            transport=httpx.MockTransport(mock_handler(ANSWER, requests, partial=True)),
        )
    )
    assert report["status"] == "observed" and report["http_status"] == 503
    assert report["api_response"]["error"]["code"] == "OLLAMA_UNAVAILABLE"
    assert report["provider_chat_requests"] == requests.count("/api/chat") == 1
    recorded = report["provider"][0]
    assert recorded["stream_complete"] is False
    assert base64.b64decode(recorded["raw_base64"]) == b'{"message":'
    assert report["output_checks"]["pydantic_valid"] is None
    assert (tmp_path / "V01/result.json").exists()
