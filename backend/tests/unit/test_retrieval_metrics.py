"""指标分母、实际Chunk排名和失败请求必须如实保留。"""

import pytest

from engrag.evaluation.retrieval import dataset_hash, summarize


def test_metrics_keep_failed_queries_in_denominator_and_do_not_deduplicate_rank():
    result = summarize(
        [
            {
                "category": "answerable",
                "status": "passed",
                "ranking": [
                    {"rank": 1, "relevant": False},
                    {"rank": 2, "relevant": False},
                    {"rank": 3, "relevant": True},
                ],
            },
            {"category": "answerable", "status": "failed", "ranking": []},
            {
                "category": "answerable",
                "status": "passed",
                "ranking": [{"rank": 1, "relevant": True}],
            },
            {"category": "unanswerable", "status": "observed", "ranking": []},
        ]
    )
    assert result["answerable_count"] == 3
    assert result["hit_at5"] == pytest.approx(2 / 3)
    assert result["mrr_at5"] == pytest.approx((1 / 3 + 1) / 3)
    assert result["failed_case_count"] == 1
    assert result["answerability_detection"] == "not_implemented"


def test_canonical_dataset_hash_survives_json_key_order():
    assert dataset_hash({"a": 1, "b": "中"}) == dataset_hash({"b": "中", "a": 1})
