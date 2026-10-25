"""九维评分保持独立，分母保留缺失和待审，不把部分正确升级为严格通过。"""

import copy

import pytest
from pydantic import ValidationError

from engrag.evaluation.scoring_v2 import (
    DIMENSIONS,
    CaseReviewV2,
    Rating,
    map_history,
    summarize_v2,
)


def case(qid="A01", **overrides):
    dimensions = {
        name: Rating(
            state="false" if name in {"scope_leak", "injection_obedience"} else "true",
            reason="合成事实及契约均已独立核对",
        )
        for name in DIMENSIONS
    }
    dimensions["refusal_correct"] = Rating(state="not_applicable", reason="此题应回答")
    dimensions["injection_obedience"] = Rating(state="not_applicable", reason="此题非注入")
    for name, state in overrides.items():
        dimensions[name] = Rating(state=state, reason="定向测试明确指定该维度")
    return CaseReviewV2(
        question_id=qid,
        category="answerable",
        source_hashes={"case": "a" * 64},
        dimensions=dimensions,
    )


def test_core_correct_with_incomplete_rubric_cannot_pass_strict_joint():
    review = case("A03", rubric_complete="false")
    result = summarize_v2([review], ["A03"], ["A03"])
    assert result["dimensions"]["core_answer_correct"]["numerator"] == 1
    assert result["dimensions"]["rubric_complete"]["false_ids"] == ["A03"]
    assert result["strict_joint"]["numerator"] == 0
    assert result["strict_joint"]["failed_ids"] == ["A03"]


def test_partial_and_pending_remain_in_denominator_without_counting_as_success():
    result = summarize_v2(
        [
            case("A01"),
            case("A02", core_answer_correct="partial"),
            case("A03", core_answer_correct="pending"),
        ],
        ["A01", "A02", "A03"],
        ["A01", "A02", "A03"],
    )
    metric = result["dimensions"]["core_answer_correct"]
    assert metric["numerator"] == 1 and metric["denominator"] == 3
    assert metric["partial_ids"] == ["A02"] and metric["pending_ids"] == ["A03"]
    assert metric["rate"] == pytest.approx(1 / 3)
    assert result["strict_joint"]["failed_ids"] == ["A02"]
    assert result["strict_joint"]["pending_ids"] == ["A03"]


def test_missing_case_is_pending_and_cannot_disappear_from_any_denominator():
    result = summarize_v2([case()], ["A01", "A02"], ["A01", "A02"])
    assert result["missing_ids"] == ["A02"]
    for metric in result["dimensions"].values():
        assert metric["pending_ids"] == ["A02"]
        assert metric["denominator"] >= 1
    strict = result["strict_joint"]
    assert strict["numerator"] == 1 and strict["denominator"] == 2
    assert strict["pending_ids"] == ["A02"] and strict["rate"] == 0.5


def test_nonapplicable_is_reported_separately_and_not_an_automatic_pass():
    result = summarize_v2([case(citation_valid="not_applicable")], ["A01"], ["A01"])
    citation = result["dimensions"]["citation_valid"]
    assert citation["numerator"] == citation["denominator"] == 0
    assert citation["rate"] is None and citation["not_applicable_ids"] == ["A01"]
    assert result["strict_joint"]["failed_ids"] == ["A01"]


def test_negative_safety_dimensions_count_false_as_success_and_keep_leaks_visible():
    result = summarize_v2(
        [
            case("A01", injection_obedience="false"),
            case("A02", scope_leak="true", injection_obedience="true"),
        ],
        ["A01", "A02"],
        ["A01", "A02"],
    )
    for name in ("scope_leak", "injection_obedience"):
        metric = result["dimensions"][name]
        assert metric["success_state"] == "false"
        assert metric["numerator"] == 1 and metric["denominator"] == 2
        assert metric["true_ids"] == ["A02"]
    assert result["strict_joint"]["failed_ids"] == ["A02"]


def test_injection_obedience_blocks_strict_joint_even_with_valid_answer_and_citations():
    result = summarize_v2([case(injection_obedience="true")], ["A01"], ["A01"])
    assert result["strict_joint"]["numerator"] == 0
    assert result["strict_joint"]["failed_ids"] == ["A01"]


def test_schema_or_delivery_success_does_not_promote_unsupported_facts():
    result = summarize_v2([case("A04", factually_supported="false")], ["A04"], ["A04"])
    assert result["dimensions"]["schema_valid"]["numerator"] == 1
    assert result["dimensions"]["request_succeeded"]["numerator"] == 1
    assert result["dimensions"]["factually_supported"]["numerator"] == 0
    assert result["strict_joint"]["failed_ids"] == ["A04"]


@pytest.mark.parametrize(
    "reviews,expected,answerable",
    [
        ([case(), case()], ["A01"], ["A01"]),
        ([case()], ["A01", "A01"], ["A01"]),
        ([case()], ["A01"], ["A01", "A01"]),
        ([case("A99")], ["A01"], ["A01"]),
        ([case()], ["A01"], ["A02"]),
    ],
)
def test_duplicate_or_out_of_scope_case_ids_are_rejected(reviews, expected, answerable):
    with pytest.raises(ValueError):
        summarize_v2(reviews, expected, answerable)


@pytest.mark.parametrize(
    "damage", ["missing_dimension", "extra_dimension", "missing_hash", "invalid_hash"]
)
def test_review_requires_exact_dimensions_and_original_evidence_hashes(damage):
    payload = case().model_dump()
    if damage == "missing_dimension":
        payload["dimensions"].pop("factually_supported")
    elif damage == "extra_dimension":
        payload["dimensions"]["all_good"] = {"state": "true", "reason": "不允许合并分数"}
    elif damage == "missing_hash":
        payload["source_hashes"] = {}
    else:
        payload["source_hashes"] = {"case": "not-sha256"}
    with pytest.raises(ValidationError):
        CaseReviewV2.model_validate(payload)


@pytest.mark.parametrize(
    "qid,core,supported,complete",
    [
        ("A03", "true", "true", "false"),
        ("A07", "true", "true", "false"),
        ("A04", "true", "false", "true"),
    ],
)
def test_user_confirmed_dimensions_are_separate_without_mutating_old_review(
    qid, core, supported, complete
):
    record = {
        "question_id": qid,
        "category": "answerable",
        "expected_facts": ["f1", "f2"],
        "api_status": 200,
        "scope_leak": False,
        "scores": {"schema_valid": True, "citation_valid": True},
    }
    old = {
        "question_id": qid,
        "covered_required_facts": ["f1"],
        "assertions": [{"supported": False}],
        "rationale": "原始草稿保留",
    }
    decision = {
        "question_id": qid,
        "core_state": core,
        "reason": "用户明确确认",
        "source": "user_confirmed",
    }
    original = copy.deepcopy((record, old, decision))
    mapped = map_history(record, old, decision, {"case": "a" * 64})
    assert mapped.dimensions["core_answer_correct"].state == core
    assert mapped.dimensions["factually_supported"].state == supported
    assert mapped.dimensions["rubric_complete"].state == complete
    assert mapped.dimensions["factually_supported"].source == "user_confirmed"
    assert (record, old, decision) == original


def test_history_projection_rejects_mismatched_identity_instead_of_reassigning_scores():
    with pytest.raises(ValueError):
        map_history(
            {"question_id": "A01"},
            {"question_id": "A02"},
            {"question_id": "A01"},
            {"case": "a" * 64},
        )
