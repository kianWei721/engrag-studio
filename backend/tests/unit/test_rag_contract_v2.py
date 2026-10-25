"""离线验证内部回答分支与可信引用构建，不证明真实模型兼容性或事实质量。"""

import copy
import hashlib
from uuid import uuid4

import pytest
from pydantic import ValidationError

from engrag.core.errors import APIError
from engrag.modules.rag.citations import build_citations
from engrag.modules.rag.schemas import (
    AnswerCitation,
    AnswerInput,
    AnswerResult,
    GeneratedAnswer,
    GeneratedRefusal,
    answer_schema,
    parse_model_answer,
)
from engrag.modules.retrieval.schemas import Evidence, SourcePosition


def evidence(text: str) -> Evidence:
    kb, revision = uuid4(), uuid4()
    return Evidence(
        knowledge_base_id=kb,
        generation_id=uuid4(),
        document_id=uuid4(),
        revision_id=revision,
        chunk_set_id=uuid4(),
        chunk_id=uuid4(),
        title="source.md",
        source_url=f"/api/v1/knowledge-bases/{kb}/revisions/{revision}/source",
        position=SourcePosition(
            start_char=0,
            end_char=len(text),
            start_byte=0,
            end_byte=len(text.encode()),
            start_line=1,
            end_line=text.count("\n") + 1,
        ),
        text=text,
        chunk_sha256=hashlib.sha256(text.encode()).hexdigest(),
        source_sha256=hashlib.sha256(text.encode()).hexdigest(),
        rank=1,
        raw_score=0.75,
    )


def test_answer_branch_requires_only_text_and_ids_without_changing_input():
    payload = {"status": "answered", "answer": "Supported fact.", "citation_ids": ["C1"]}
    before = copy.deepcopy(payload)
    result = parse_model_answer(payload)
    assert isinstance(result, GeneratedAnswer)
    assert result.answer == payload["answer"] and result.citation_ids == ["C1"]
    assert payload == before


def test_refusal_branch_contains_only_status():
    result = parse_model_answer({"status": "insufficient_evidence"})
    assert isinstance(result, GeneratedRefusal)
    assert result.model_dump() == {"status": "insufficient_evidence"}


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"status": "failed"},
        {"status": "answered", "answer": "Fact."},
        {"status": "answered", "answer": "", "citation_ids": ["C1"]},
        {"status": "answered", "answer": " \n\t", "citation_ids": ["C1"]},
        {"status": "answered", "answer": "x" * 2049, "citation_ids": ["C1"]},
        {"status": "answered", "answer": "Fact.", "citation_ids": []},
        {"status": "answered", "answer": "Fact.", "citation_ids": ["C1"] * 6},
        {"status": "answered", "answer": "Fact.", "citation_ids": "C1"},
        {"status": "answered", "answer": "Fact.", "citation_ids": [1]},
        {"status": "answered", "answer": "Fact.", "citation_ids": ["C0"]},
        {"status": "answered", "answer": "Fact.", "citation_ids": ["C01"]},
        {"status": "answered", "answer": "Fact.", "citation_ids": ["C1\n"]},
        {"status": "answered", "answer": "Fact.", "citation_ids": ["C1"], "quote": "Fact."},
        {"status": "answered", "answer": 1, "citation_ids": ["C1"]},
        {"status": "insufficient_evidence", "answer": ""},
        {"status": "insufficient_evidence", "answer": "guess"},
        {"status": "insufficient_evidence", "citation_ids": []},
        {"status": "insufficient_evidence", "citation_ids": ["C1"]},
        {"status": "insufficient_evidence", "citations": []},
        {"status": "insufficient_evidence", "source_url": "https://untrusted.example"},
        {"status": "insufficient_evidence", "answer": "", "citations": []},
    ],
)
def test_illegal_branch_combinations_are_rejected_without_normalization(payload):
    before = copy.deepcopy(payload)
    with pytest.raises(ValidationError):
        parse_model_answer(payload)
    assert payload == before


def test_schema_describes_both_strict_branches_without_claiming_provider_support():
    schema = answer_schema()
    branches = schema.get("oneOf", schema.get("anyOf", []))
    assert len(branches) == 2
    resolved = [
        schema["$defs"][x["$ref"].rsplit("/", 1)[1]] if "$ref" in x else x for x in branches
    ]
    by_status = {branch["properties"]["status"]["const"]: branch for branch in resolved}
    refusal = by_status["insufficient_evidence"]
    answered = by_status["answered"]
    assert refusal["additionalProperties"] is False
    assert set(refusal["properties"]) == set(refusal["required"]) == {"status"}
    assert answered["additionalProperties"] is False
    assert set(answered["required"]) == {"status", "answer", "citation_ids"}
    assert "quote" not in answered["properties"] and "citations" not in answered["properties"]


@pytest.mark.parametrize(
    "text", ["中文来源。\n第二行。", "first\r\nsecond\r\n", "```java\nint x = 1;\n```"]
)
def test_builder_copies_entire_verified_chunk_without_rewriting(text):
    item = evidence(text)
    citations = build_citations(
        ["C1"], (item,), str(item.knowledge_base_id), str(item.generation_id)
    )
    assert len(citations) == 1
    assert citations[0].id == "C1" and citations[0].quote == text
    assert citations[0].evidence == item
    assert citations[0].quote.encode() == text.encode()


@pytest.mark.parametrize("ids", [["C99"], ["C1", "C1"]])
def test_builder_rejects_unknown_or_duplicate_request_scoped_ids(ids):
    item = evidence("Original.")
    with pytest.raises(APIError) as caught:
        build_citations(ids, (item,), str(item.knowledge_base_id), str(item.generation_id))
    assert caught.value.status_code == 502
    assert caught.value.code == "MODEL_CITATION_INVALID"


@pytest.mark.parametrize(
    "damage", ["knowledge_base", "generation", "hash", "char_length", "byte_length"]
)
def test_builder_fails_closed_for_wrong_identity_or_corrupt_selected_source(damage):
    original = evidence("中\r\nOriginal.")
    if damage == "knowledge_base":
        damaged = original.model_copy(update={"knowledge_base_id": uuid4()})
    elif damage == "generation":
        damaged = original.model_copy(update={"generation_id": uuid4()})
    elif damage == "hash":
        damaged = original.model_copy(update={"chunk_sha256": "0" * 64})
    else:
        field = "end_char" if damage == "char_length" else "end_byte"
        position = original.position.model_copy(
            update={field: getattr(original.position, field) + 1}
        )
        damaged = original.model_copy(update={"position": position})
    with pytest.raises(APIError) as caught:
        build_citations(
            ["C1"], (damaged,), str(original.knowledge_base_id), str(original.generation_id)
        )
    assert caught.value.status_code == 503
    assert caught.value.code == "ANSWER_EVIDENCE_CORRUPT"


def test_builder_checks_uncited_prompt_source_identity_too():
    first = evidence("Cited source.")
    second = evidence("Uncited source.")
    second = second.model_copy(update={"generation_id": first.generation_id})
    with pytest.raises(APIError) as caught:
        build_citations(
            ["C1"], (first, second), str(first.knowledge_base_id), str(first.generation_id)
        )
    assert caught.value.status_code == 503
    assert caught.value.code == "ANSWER_EVIDENCE_CORRUPT"


def test_public_contract_field_names_stay_compatible():
    assert set(AnswerInput.model_fields) == {"query", "top_k"}
    assert set(AnswerCitation.model_fields) == {"id", "quote", "evidence"}
    assert set(AnswerResult.model_fields) == {
        "status",
        "answer",
        "citations",
        "model_info",
        "usage",
        "generation_id",
        "knowledge_base_id",
        "trace_id",
        "configuration",
        "diagnostics_ms",
        "support_assessment",
    }
