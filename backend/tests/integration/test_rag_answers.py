"""真实SQLite和SDK本地向量存储、Fake模型；不作为语义质量验证。"""

import asyncio
import json
import time
from uuid import uuid4

import pytest
from qdrant_client import QdrantClient
from test_index_builds import FakeEmbedding

from engrag.adapters.chat.base import ChatModelError
from engrag.adapters.chat.fake import FakeChatModel
from engrag.core.document_access import DocumentReadPolicy
from engrag.modules.indexing.api import EvidenceResponse, SearchInput
from engrag.modules.knowledge.models import DocumentRevision
from engrag.modules.rag.schemas import AnswerInput
from engrag.modules.rag.service import AnswerService
from engrag.modules.retrieval.service import RetrievalService

GOOD = {
    "status": "answered",
    "answer": "Invalidate cache.",
    "citation_ids": ["C1"],
}


class RedactedHeaders(dict):
    def __repr__(self):
        return "{Authorization: <redacted>}"


class HookModel(FakeChatModel):
    def __init__(self, payload=None, hook=None):
        super().__init__([GOOD if payload is None else payload])
        self.hook, self.started_calls, self.identity_calls = hook, 0, 0

    async def identity(self):
        self.identity_calls += 1
        return await super().identity()

    async def chat(self, messages, schema):
        self.started_calls += 1
        if self.hook:
            self.hook(messages)
        return await super().chat(messages, schema)


@pytest.fixture
def rag(application):
    client, headers, app, config = application
    headers = RedactedHeaders(headers)
    local = QdrantClient(":memory:")
    config.embedding_enabled = True
    config.llm_context_tokens, config.llm_max_output_tokens = 2048, 64
    index = app.state.index_service
    index.client, index._embedding = local, FakeEmbedding()
    model = HookModel()
    app.state.chat_model = model
    kb = client.post("/api/v1/knowledge-bases", headers=headers, json={"name": "RAG"}).json()["id"]
    base = f"/api/v1/knowledge-bases/{kb}"
    imported = client.post(
        base + "/documents?filename=cache.md",
        headers=headers,
        content=b"# Cache\nInvalidate cache.",
    ).json()
    built = client.post(
        base + "/index-builds", headers=headers, json={"request_id": str(uuid4())}
    ).json()
    try:
        yield client, headers, app, config, index, model, kb, base, imported, built
    finally:
        local.close()


def ask(rag, **kwargs):
    client, headers, _, _, _, _, _, base, *_ = rag
    return client.post(
        base + "/rag/answers", headers=headers, json={"query": "cache update", "top_k": 1, **kwargs}
    )


@pytest.mark.parametrize("authorization", [None, "Bearer wrong"])
def test_auth_precedes_retrieval_body_and_model(rag, monkeypatch, authorization):
    client, _, _, _, _, model, _, base, *_ = rag

    def forbidden(*args):
        pytest.fail("未经认证不得进入正式检索")

    monkeypatch.setattr(RetrievalService, "retrieve_locked", forbidden)
    headers = {} if authorization is None else {"Authorization": authorization}
    response = client.post(base + "/rag/answers", headers=headers, content=b"{")
    assert response.status_code == 401
    assert model.started_calls == model.identity_calls == 0


def test_answer_uses_formal_retrieval_once_and_exact_original_source(rag, monkeypatch):
    client, headers, _, _, index, model, _, _, _, built = rag
    count = 0
    formal = RetrievalService.retrieve_locked

    def counted(*args, **kwargs):
        nonlocal count
        count += 1
        return formal(*args, **kwargs)

    monkeypatch.setattr(RetrievalService, "retrieve_locked", counted)
    response = ask(rag)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "answered" and result["generation_id"] == built["generation"]["id"]
    assert count == model.started_calls == 1
    citation = result["citations"][0]
    evidence = citation["evidence"]
    original = client.get(evidence["source_url"], headers=headers).content
    assert (
        original[evidence["position"]["start_byte"] : evidence["position"]["end_byte"]].decode()
        == evidence["text"]
    )
    assert citation["quote"] == evidence["text"]
    assert result["trace_id"] == response.headers["x-trace-id"]
    assert result["support_assessment"] == "citation_and_exact_quote_only"
    assert all(value >= 0 for value in result["diagnostics_ms"].values())
    sent = json.loads(model.calls[0]["messages"][1]["content"])
    assert sent["untrusted_evidence"] == [{"id": "C1", "text": evidence["text"]}]
    assert index.response_gate.acquire(False)
    index.response_gate.release()


def test_no_evidence_does_not_call_any_model_method(rag):
    _, _, _, _, index, model, kb, _, imported, *_ = rag
    index.invalidate(kb, imported["document_id"])
    response = ask(rag)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "insufficient_evidence"
    assert response.json()["citations"] == []
    assert response.json()["model_info"] is None
    assert model.started_calls == model.identity_calls == 0


def test_candidates_may_explicitly_have_insufficient_support(rag):
    rag[2].state.chat_model = HookModel({"status": "insufficient_evidence"})
    response = ask(rag)
    assert response.status_code == 200
    assert response.json()["status"] == "insufficient_evidence"
    assert response.json()["answer"] == "" and response.json()["citations"] == []
    assert response.json()["configuration"]["model_calls"] == 1


@pytest.mark.parametrize(
    "payload,code",
    [
        (
            {**GOOD, "citation_ids": ["C99"]},
            "MODEL_CITATION_INVALID",
        ),
        ({**GOOD, "quote": "invented"}, "MODEL_SCHEMA_INVALID"),
        ({**GOOD, "citation_ids": ["C0"]}, "MODEL_SCHEMA_INVALID"),
        ({**GOOD, "citation_ids": ["C1", "C1"]}, "MODEL_CITATION_INVALID"),
        ({**GOOD, "citation_ids": []}, "MODEL_SCHEMA_INVALID"),
        ({**GOOD, "answer": ""}, "MODEL_SCHEMA_INVALID"),
        ({**GOOD, "status": "failed"}, "MODEL_SCHEMA_INVALID"),
        ({**GOOD, "source_url": "https://untrusted.example"}, "MODEL_SCHEMA_INVALID"),
        (
            {"status": "insufficient_evidence", "answer": "guess"},
            "MODEL_SCHEMA_INVALID",
        ),
        (
            {"status": "insufficient_evidence", "citation_ids": ["C1"]},
            "MODEL_SCHEMA_INVALID",
        ),
        (
            {"status": "insufficient_evidence", "answer": "", "citations": []},
            "MODEL_SCHEMA_INVALID",
        ),
    ],
)
def test_invalid_output_is_whole_response_failure_without_repair(rag, payload, code):
    model = HookModel(payload)
    rag[2].state.chat_model = model
    response = ask(rag)
    assert response.status_code == 502, response.text
    assert response.json()["error"]["code"] == code
    assert "answer" not in response.json() and model.started_calls == 1


@pytest.mark.parametrize(
    "code,status",
    [
        ("OLLAMA_TIMEOUT", 504),
        ("OLLAMA_UNAVAILABLE", 503),
        ("MODEL_OUTPUT_INVALID", 502),
        ("MODEL_OUTPUT_INCOMPLETE", 502),
        ("OLLAMA_RESPONSE_INVALID", 502),
    ],
)
def test_model_failures_are_non_2xx_without_fallback(rag, code, status):
    def fail(messages):
        raise ChatModelError(code)

    model = HookModel(hook=fail)
    rag[2].state.chat_model = model
    response = ask(rag)
    assert response.status_code == status and response.json()["error"]["code"] == code
    assert model.started_calls == 1


def test_publication_during_generation_keeps_original_generation(rag):
    _, _, app, _, index, model, kb, _, _, built = rag

    def publish(messages):
        assert index.response_gate.acquire(False)
        index.response_gate.release()
        index.knowledge.ingest(kb, "cache.md", b"Updated cache guidance.")
        index.build(kb, str(uuid4()))

    model.hook = publish
    response = ask(rag)
    assert response.status_code == 200, response.text
    assert response.json()["generation_id"] == built["generation"]["id"]
    assert index.active(kb)["generation"]["id"] != response.json()["generation_id"]
    assert response.json()["citations"][0]["evidence"]["text"] == "# Cache\nInvalidate cache."


@pytest.mark.parametrize(
    "change,status,code",
    [
        ("delete", 409, "ANSWER_EVIDENCE_INVALIDATED"),
        ("revoke", 403, "DOCUMENT_ACCESS_DENIED"),
        ("source", 503, "ANSWER_EVIDENCE_CORRUPT"),
        ("vector", 503, "ANSWER_EVIDENCE_CORRUPT"),
        ("gc", 409, "ANSWER_GENERATION_INVALIDATED"),
        ("stamp", 503, "ANSWER_EVIDENCE_CORRUPT"),
    ],
)
def test_source_changes_during_generation_fail_closed(rag, change, status, code, monkeypatch):
    _, _, _, _, index, model, kb, _, imported, built = rag

    def mutate(messages):
        if change == "delete":
            index.invalidate(kb, imported["document_id"])
        elif change == "revoke":
            with index.response_gate:
                index.knowledge.read_policy = DocumentReadPolicy(
                    frozenset([imported["document_id"]])
                )
        elif change == "source":
            with index.response_gate, index.knowledge.db.sessions() as session:
                revision = session.get(DocumentRevision, imported["revision"]["id"])
                blob = index.knowledge.storage.root / "blobs" / revision.blob_key
                assert blob.is_relative_to(index.knowledge.storage.root)
                blob.write_bytes(b"corrupt")
        elif change == "vector":
            with index.response_gate:
                index.client.delete_collection(built["generation"]["collection_name"])
        elif change == "gc":
            index.knowledge.ingest(kb, "cache.md", b"Updated cache guidance.")
            index.build(kb, str(uuid4()))
            index.collect(kb, built["generation"]["id"])
        else:
            original = index._answer_stamp
            monkeypatch.setattr(
                index,
                "_answer_stamp",
                lambda gen: {**original(gen), "integrity_fingerprint": "0" * 64},
            )

    model.hook = mutate
    response = ask(rag)
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code
    assert "citations" not in response.json()


def test_all_prompt_sources_are_rechecked_even_when_not_cited(rag):
    _, _, app, _, index, _, kb, _, imported, *_ = rag
    other = index.knowledge.ingest(kb, "other.txt", b"Other fact.")
    index.build(kb, str(uuid4()))
    documents = {
        "# Cache\nInvalidate cache.": imported["document_id"],
        "Other fact.": other["document_id"],
    }
    model = HookModel()

    def invalidate_unused(messages):
        sent = json.loads(messages[1]["content"])["untrusted_evidence"]
        assert len(sent) == 2
        _, second = sent
        model.responses = [
            {
                "status": "answered",
                "answer": "Short fact.",
                "citation_ids": ["C1"],
            }
        ]
        index.invalidate(kb, documents[second["text"]])

    model.hook = invalidate_unused
    app.state.chat_model = model
    response = ask(rag, top_k=2)
    assert (
        response.status_code == 409
        and response.json()["error"]["code"] == "ANSWER_EVIDENCE_INVALIDATED"
    )


def test_final_verification_deadline_expires_without_answer_or_lock_leak(rag, monkeypatch):
    index = rag[4]
    original = index.validate_answer_evidence_locked

    def expired(kb, stamp, selected, deadline):
        return original(kb, stamp, selected, time.monotonic() - 1)

    monkeypatch.setattr(index, "validate_answer_evidence_locked", expired)
    response = ask(rag)
    assert response.status_code == 504 and response.json()["error"]["code"] == "RAG_TIMEOUT"
    assert index.response_gate.acquire(False)
    index.response_gate.release()


def test_cancelled_capture_waiter_releases_gate(rag):
    index, model = rag[4], rag[5]

    async def exercise():
        service = AnswerService(index, model, rag[3])
        index.response_gate.acquire()
        task = asyncio.create_task(service.prepare(rag[6], AnswerInput(query="cache"), "a" * 32))
        await asyncio.sleep(0.02)
        task.cancel()
        index.response_gate.release()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert index.response_gate.acquire(False)
        index.response_gate.release()
        assert model.started_calls == 0

    asyncio.run(exercise())


def test_final_response_gate_wait_is_bounded(rag):
    index = rag[4]

    async def exercise():
        index.response_gate.acquire()
        try:
            response = EvidenceResponse(
                index, rag[6], SearchInput(query="cache"), deadline=time.monotonic() + 0.03
            )
            with pytest.raises(Exception) as caught:
                await response({}, None, None)
            assert getattr(caught.value, "code", None) == "RAG_TIMEOUT"
        finally:
            index.response_gate.release()
        assert index.response_gate.acquire(False)
        index.response_gate.release()

    asyncio.run(exercise())


def test_total_deadline_cancels_model_wait_without_success(rag):
    class WaitingModel(HookModel):
        async def chat(self, messages, schema):
            self.started_calls += 1
            await asyncio.Event().wait()

    rag[3].rag_timeout_seconds = 0.1
    model = WaitingModel()
    rag[2].state.chat_model = model
    response = ask(rag)
    assert response.status_code == 504 and response.json()["error"]["code"] == "RAG_TIMEOUT"
    assert model.started_calls == 1


def test_expired_final_preparation_never_sends_answer(rag, monkeypatch):
    original = rag[4].validate_answer_evidence_locked

    def late(*args):
        original(*args)
        time.sleep(0.15)

    rag[3].rag_timeout_seconds = 0.1
    monkeypatch.setattr(rag[4], "validate_answer_evidence_locked", late)
    response = ask(rag)
    assert response.status_code == 504 and "answer" not in response.json()
    assert rag[4].response_gate.acquire(False)
    rag[4].response_gate.release()


def test_disabled_model_is_explicit_not_fake_fallback(rag):
    rag[2].state.chat_model = None
    response = ask(rag)
    assert response.status_code == 503 and response.json()["error"]["code"] == "LLM_NOT_CONFIGURED"


def test_valid_quote_is_not_reported_as_semantic_fact_verification(rag):
    rag[2].state.chat_model = HookModel({**GOOD, "answer": "Cache remains unchanged forever."})
    response = ask(rag)
    # 此处刻意给出不受原文支持的事实，证明契约检查不能冒充语义评判。
    assert response.status_code == 200
    assert response.json()["support_assessment"] == "citation_and_exact_quote_only"
    assert "facts_verified" not in response.json()


def test_server_citation_preserves_unicode_crlf_and_code_source_bytes(rag):
    client, headers, app, _, index, _, kb, *_ = rag
    original = "# 来源\r\n中文行。\r\n```java\r\nint x = 1;\r\n```\r\n".encode()
    index.knowledge.ingest(kb, "unicode.md", original)
    index.build(kb, str(uuid4()))
    model = HookModel()

    def cite_unicode(messages):
        sent = json.loads(messages[1]["content"])["untrusted_evidence"]
        selected = next(item for item in sent if "中文行。" in item["text"])
        model.responses = [{**GOOD, "citation_ids": [selected["id"]]}]

    model.hook = cite_unicode
    app.state.chat_model = model
    response = ask(rag, top_k=2)
    assert response.status_code == 200, response.text
    citation = response.json()["citations"][0]
    evidence = citation["evidence"]
    downloaded = client.get(evidence["source_url"], headers=headers).content
    position = evidence["position"]
    assert downloaded == original
    assert (
        citation["quote"]
        == evidence["text"]
        == downloaded.decode()[position["start_char"] : position["end_char"]]
    )
    assert citation["quote"].encode() == downloaded[position["start_byte"] : position["end_byte"]]
    assert model.started_calls == 1
