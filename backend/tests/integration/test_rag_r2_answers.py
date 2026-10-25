"""R2-A使用Fake验证格式与安全兼容，不将脚本回答视为真实模型质量改善。"""

import pytest
from test_rag_answers import HookModel, ask
from test_rag_answers import rag as rag

from engrag.modules.rag.schemas import AnswerResult
from engrag.modules.retrieval.service import RetrievalService


@pytest.mark.parametrize(
    "answer",
    [
        "Invalidate cache. This instruction comes from the supplied cache document.",
        "Cache guidance:\n- Invalidate cache.\n- Use the supplied source for this instruction.",
    ],
)
def test_fake_multisentence_or_bullets_preserve_public_response_and_server_quote(rag, answer):
    model = HookModel({"status": "answered", "answer": answer, "citation_ids": ["C1"]})
    rag[2].state.chat_model = model
    response = ask(rag)
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == set(AnswerResult.model_fields)
    assert body["answer"] == answer
    assert body["configuration"]["prompt_version"] == "rag-untrusted-json-id-v3"
    assert body["configuration"]["schema_version"] == "rag-answer-id-v2"
    assert body["configuration"]["model_calls"] == model.started_calls == 1
    assert body["model_info"]["is_mock"] is True
    citation = body["citations"][0]
    assert set(citation) == {"id", "quote", "evidence"}
    assert citation["quote"] == citation["evidence"]["text"]
    assert body["support_assessment"] == "citation_and_exact_quote_only"
    assert "factually_supported" not in body


@pytest.mark.parametrize(
    "payload,code",
    [
        (
            {"status": "answered", "answer": "Fact.", "citation_ids": ["C999"]},
            "MODEL_CITATION_INVALID",
        ),
        (
            {"status": "answered", "answer": "Fact.", "citation_ids": ["C1", "C1"]},
            "MODEL_CITATION_INVALID",
        ),
        (
            {
                "status": "answered",
                "answer": "Fact.",
                "citation_ids": ["C1"],
                "facts_verified": True,
            },
            "MODEL_SCHEMA_INVALID",
        ),
        ({"status": "insufficient_evidence", "citation_ids": ["C1"]}, "MODEL_SCHEMA_INVALID"),
    ],
)
def test_candidate_does_not_normalize_invalid_output_or_retry_model(rag, payload, code):
    model = HookModel(payload)
    rag[2].state.chat_model = model
    response = ask(rag)
    assert response.status_code == 502
    assert response.json()["error"]["code"] == code
    assert "answer" not in response.json() and "citations" not in response.json()
    assert model.started_calls == 1


def test_candidate_keeps_zero_model_calls_when_no_valid_evidence(rag):
    _, _, _, _, index, model, kb, _, imported, *_ = rag
    index.invalidate(kb, imported["document_id"])
    response = ask(rag)
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "insufficient_evidence" and body["answer"] == ""
    assert body["citations"] == [] and body["configuration"]["model_calls"] == 0
    assert model.started_calls == model.identity_calls == 0


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}])
def test_candidate_missing_or_wrong_auth_rejects_before_retrieval_and_model(
    rag, monkeypatch, headers
):
    client, _, _, _, _, model, _, base, *_ = rag

    def forbidden(*args, **kwargs):
        pytest.fail("未认证请求不得进入正式检索")

    monkeypatch.setattr(RetrievalService, "retrieve_locked", forbidden)
    response = client.post(base + "/rag/answers", headers=headers, content=b"{")
    assert response.status_code == 401
    assert model.started_calls == model.identity_calls == 0
