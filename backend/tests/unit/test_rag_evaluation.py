"""评测框架离线测试；不以Mock结果描述真实模型能力。"""

import asyncio
import base64
import json

import httpx
import pytest
from test_chat_model import DIGEST, MESSAGES, SCHEMA, responses

from engrag.adapters.chat.base import ChatModelError
from engrag.adapters.chat.ollama import OllamaChatModel
from engrag.core.config import Settings
from engrag.evaluation.observation import ObservedStream, RecordingTransport, export_records
from engrag.evaluation.rag import apply_review, provider_fields, summarize, technical_scores


@pytest.mark.parametrize(
    "failure,code",
    [
        ("length", "MODEL_OUTPUT_INCOMPLETE"),
        ("bad_json", "MODEL_OUTPUT_INVALID"),
        ("missing_done", "OLLAMA_RESPONSE_INVALID"),
    ],
)
def test_adapter_rejects_but_observer_keeps_real_shape_fake_response(failure, code):
    async def exercise():
        def handle(request):
            response = responses(request)
            if request.url.path == "/api/chat":
                raw = response.json()
                raw["eval_count"] = 64
                if failure == "length":
                    raw["done_reason"] = "length"
                    raw["message"]["content"] = '{"answer":"unfinished'
                if failure == "bad_json":
                    raw["message"]["content"] = "{"
                if failure == "missing_done":
                    raw["done"] = False
                return httpx.Response(200, json=raw)
            return response

        transport = RecordingTransport(httpx.MockTransport(handle))
        model = OllamaChatModel(
            Settings(ollama_model_digest=DIGEST),
            httpx.AsyncClient(base_url="http://localhost", transport=transport),
        )
        try:
            with pytest.raises(ChatModelError) as error:
                await model.chat(MESSAGES, SCHEMA)
            assert error.value.code == code
            exported, leaked = export_records(transport.records, "private-token-never-sent")
            assert len(exported) == 1 and not leaked
            assert exported[0]["stream_complete"]
            assert exported[0]["response"]["eval_count"] == 64
            assert (
                json.loads(base64.b64decode(exported[0]["raw_base64"])) == exported[0]["response"]
            )
        finally:
            await model.close()

    asyncio.run(exercise())


def test_observer_preserves_partial_stream_and_exception():
    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"message":'
            raise httpx.ReadError("private network error")

        async def aclose(self):
            pass

    async def exercise():
        record = {
            "stream_complete": False,
            "observed_byte_count": 0,
            "capture_limit_exceeded": False,
        }
        stream = ObservedStream(Broken(), record)
        with pytest.raises(httpx.ReadError):
            async for _ in stream:
                pass
        exported, _ = export_records([record], "secret")
        assert not exported[0]["stream_complete"]
        assert not exported[0]["plaintext_original_preserved"]
        assert base64.b64decode(exported[0]["raw_base64"]) == b'{"message":'

    asyncio.run(exercise())


def test_capture_redacts_actual_token_and_does_not_store_request_headers():
    token = "random-ephemeral-secret"

    async def exercise():
        transport = RecordingTransport(
            httpx.MockTransport(lambda request: httpx.Response(200, json={"value": token}))
        )
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            await client.post(
                "/api/chat",
                json={"model": "test", "messages": []},
                headers={"Authorization": f"Bearer {token}"},
            )
        exported, leaked = export_records(transport.records, token)
        assert leaked and token not in json.dumps(exported)
        assert "Authorization" not in json.dumps(exported)
        assert exported[0]["raw_redacted"] and not exported[0]["plaintext_original_preserved"]

    asyncio.run(exercise())


def test_thinking_is_observed_separately_not_inferred_from_request():
    observed = provider_fields(
        {
            "done_reason": "stop",
            "message": {"content": "{}", "thinking": "reasoning"},
            "eval_count": 10,
        }
    )
    assert observed["thinking_characters"] == 9
    assert provider_fields(None)["thinking_characters"] is None


def test_schema_success_cannot_automatically_pass_semantic_fact_check():
    record = {
        "question_id": "A01",
        "category": "answerable",
        "expected_evidence": ["architecture"],
        "generation_id": "g",
        "knowledge_base": "engineering",
        "api_status": 200,
        "api_response": {"status": "insufficient_evidence", "answer": "", "citations": []},
        "retrieval_ranking": [{"document": "architecture", "rank": 1}],
        "rag_retrieval_ranking": [{"document": "architecture", "rank": 1}],
        "selected_evidence": [],
    }
    scores = technical_scores(record, {}, {"document_ids": {}})
    assert scores["schema_valid"] is True and scores["citation_valid"] is None
    assert scores["answer_correct"] is None and scores["factually_supported"] is None
    record.update(scores=scores, result_status="completed")
    totals = summarize([record], [f"A{i:02}" for i in range(1, 13)])
    assert totals["hit_at5"] == 1 / 12 and len(totals["not_run"]) == 11
    assert totals["answer_correct"]["evaluated_denominator"] == 0


def test_duplicate_results_are_rejected_instead_of_best_of_retry():
    record = {"question_id": "A01"}
    with pytest.raises(ValueError):
        summarize([record, record], ["A01"])


def test_baseline_hit_cannot_replace_missing_actual_rag_hit():
    record = {
        "category": "answerable",
        "expected_evidence": ["architecture"],
        "retrieval_ranking": [{"document": "architecture", "rank": 1}],
        "rag_retrieval_ranking": [{"document": "other", "rank": 1}],
    }
    scores = technical_scores(record, {}, {"document_ids": {}})
    assert scores["baseline_hit_at5"] is True
    assert scores["retrieval_hit_at5"] is False and scores["retrieval_reciprocal_rank"] == 0


def test_fact_review_does_not_relabel_correct_citation_as_supported_fact():
    answer = "Cache invalidation guarantees atomic cross-system transactions."
    record = {
        "question_id": "A04",
        "actual_answer": answer,
        "expected_facts": ["invalidate"],
        "selected_evidence": [{"text": "Invalidate cache. No cross-system transaction."}],
        "scores": {"citation_valid": True, "schema_valid": True},
    }
    review = {
        "question_id": "A04",
        "reviewer": "assistant_draft",
        "human_confirmed": False,
        "answer_correct": False,
        "covered_required_facts": [],
        "assertions": [
            {"text": answer, "supported": False, "rationale": "原文明确否定跨系统事务保证"}
        ],
    }
    graded = apply_review(record, review)
    assert graded["scores"]["citation_valid"] is True
    assert graded["scores"]["factually_supported"] is False
    assert graded["scores"]["semantic_review_status"] == "assistant_draft_pending_user_review"
    assert "factually_supported" not in record["scores"]


def test_review_cannot_claim_unsupported_coverage_or_missing_source_proof():
    record = {
        "question_id": "A01",
        "actual_answer": "A claim",
        "expected_facts": ["f1", "f2"],
        "selected_evidence": [],
        "scores": {},
    }
    with pytest.raises(ValueError):
        apply_review(
            record,
            {
                "question_id": "A01",
                "reviewer": "draft",
                "answer_correct": True,
                "covered_required_facts": ["f1"],
            },
        )


def test_oversized_response_is_saved_as_limited_prefix_not_full_original():
    async def exercise():
        transport = RecordingTransport(
            httpx.MockTransport(
                lambda request: httpx.Response(200, content=b"x" * (1024 * 1024 + 100))
            )
        )
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            await client.post("/api/chat", json={"messages": []})
        exported, _ = export_records(transport.records, "secret")
        assert exported[0]["capture_limit_exceeded"]
        assert not exported[0]["plaintext_original_preserved"]
        assert len(base64.b64decode(exported[0]["raw_base64"])) == 1024 * 1024 + 1

    asyncio.run(exercise())


def test_request_is_checkpointed_before_waiting_for_provider():
    async def exercise():
        snapshots = []

        def handler(request):
            assert snapshots and snapshots[0][0]["request_prepared"]
            assert "http_status" not in snapshots[0][0]
            return httpx.Response(200, json={"done": True})

        transport = RecordingTransport(httpx.MockTransport(handler))
        transport.on_update = lambda: snapshots.append(
            export_records(transport.records, "secret")[0]
        )
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            await client.post("/api/chat", json={"model": "test", "messages": []})
        assert snapshots[-1][0]["stream_complete"]

    asyncio.run(exercise())
