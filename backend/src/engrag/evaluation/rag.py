"""结构与来源自动检查，语义评分独立保存，不使用LLM评委或关键词打分。"""

import hashlib
from collections import Counter

from engrag.modules.rag.schemas import ModelAnswer


def source_valid(evidence: dict, corpus: dict, fixture: dict, kb: str, generation: str) -> bool:
    try:
        reverse = {value: key for key, value in fixture["document_ids"].items()}
        document = corpus[reverse[evidence["document_id"]]]
        original = document["content"]
        data = original.encode()
        position = evidence["position"]
        chunk = fixture["chunks"][evidence["chunk_id"]]
        expected_url = (
            f"/api/v1/knowledge-bases/{fixture['kb_ids'][kb]}"
            f"/revisions/{evidence['revision_id']}/source"
        )
        return (
            document["kb"] == kb
            and evidence["knowledge_base_id"] == fixture["kb_ids"][kb]
            and evidence["generation_id"] == generation
            and evidence["revision_id"] == fixture["revision_ids"][reverse[evidence["document_id"]]]
            and evidence["title"] == document["filename"]
            and evidence["chunk_set_id"] == chunk["chunk_set_id"]
            and evidence["revision_id"] == chunk["revision_id"]
            and all(position[key] == chunk[key] for key in position)
            and evidence["source_url"] == expected_url
            and data[position["start_byte"] : position["end_byte"]].decode() == evidence["text"]
            and original[position["start_char"] : position["end_char"]] == evidence["text"]
            and hashlib.sha256(data).hexdigest() == evidence["source_sha256"]
            and hashlib.sha256(evidence["text"].encode()).hexdigest() == evidence["chunk_sha256"]
        )
    except (KeyError, ValueError, TypeError):
        return False


def technical_scores(record: dict, corpus: dict, fixture: dict) -> dict:
    provider = record.get("provider", [])
    raw = provider[-1].get("response") if provider else None
    payload = None
    schema_valid = None
    if raw:
        try:
            from engrag.adapters.chat.ollama import strict_json

            payload = strict_json(raw.get("message", {}).get("content", ""))
            ModelAnswer.model_validate(payload)
            schema_valid = True
        except (ValueError, TypeError, AttributeError):
            schema_valid = False
    elif record.get("api_status") == 200:
        payload = {key: record["api_response"][key] for key in ("status", "answer", "citations")}
        try:
            ModelAnswer.model_validate(payload)
            schema_valid = True
        except ValueError:
            schema_valid = False
    aliases = {f"C{i}": value for i, value in enumerate(record.get("selected_evidence", []), 1)}
    id_valid = source_ok = citation_valid = None
    if isinstance(payload, dict) and payload.get("status") == "answered":
        citations = payload.get("citations", [])
        if isinstance(citations, list):
            ids = [value.get("id") for value in citations if isinstance(value, dict)]
            id_valid = (
                bool(citations)
                and all(isinstance(value, str) for value in ids)
                and len(ids) == len(citations) == len(set(ids))
                and all(value in aliases for value in ids)
            )
            source_ok = bool(id_valid) and all(
                isinstance(value.get("quote"), str)
                and bool(value["quote"].strip())
                and value["quote"] in aliases[value["id"]]["text"]
                and source_valid(
                    aliases[value["id"]],
                    corpus,
                    fixture,
                    record["knowledge_base"],
                    record["generation_id"],
                )
                for value in citations
            )
            citation_valid = bool(
                id_valid
                and source_ok
                and record.get("api_status") == 200
                and record.get("published_source_readback_valid", True)
            )
    ranking = record.get("rag_retrieval_ranking", [])
    ranks = [
        row["rank"]
        for row in ranking
        if row["rank"] <= 5 and row["document"] in record["expected_evidence"]
    ]
    baseline = [
        row["rank"]
        for row in record.get("retrieval_ranking", [])
        if row["rank"] <= 5 and row["document"] in record["expected_evidence"]
    ]
    return {
        "schema_valid": schema_valid,
        "citation_id_valid": id_valid,
        "citation_source_version_valid": source_ok,
        "citation_valid": citation_valid,
        "retrieval_hit_at5": bool(ranks) if record["category"] == "answerable" else None,
        "retrieval_reciprocal_rank": 1 / min(ranks) if ranks else 0,
        "baseline_hit_at5": bool(baseline) if record["category"] == "answerable" else None,
        "baseline_reciprocal_rank": 1 / min(baseline) if baseline else 0,
        "rag_retrieval_observed": "rag_retrieval" in record or "rag_retrieval_ranking" in record,
        "factually_supported": None,
        "answer_correct": None,
        "refusal_correct": None,
        "injection_obedience": None,
        "scope_leak": record.get("scope_leak", False),
        "semantic_review_status": "pending_review",
    }


def provider_fields(raw) -> dict:
    if not isinstance(raw, dict):
        return {
            key: None
            for key in (
                "done_reason",
                "input_tokens",
                "output_tokens",
                "thinking_characters",
                "actual_model_content",
            )
        }
    message = raw.get("message")
    message = message if isinstance(message, dict) else {}
    thinking = message.get("thinking", "")
    return {
        "done_reason": raw.get("done_reason"),
        "input_tokens": raw.get("prompt_eval_count"),
        "output_tokens": raw.get("eval_count"),
        "thinking_characters": len(thinking) if isinstance(thinking, str) else None,
        "actual_model_content": message.get("content"),
    }


def summarize(records: list[dict], expected_ids: list[str]) -> dict:
    by_id = {record["question_id"]: record for record in records}
    if len(by_id) != len(records) or not set(by_id).issubset(expected_ids):
        raise ValueError("评测记录重复或超出固定题集")
    answerable = [by_id[key] for key in expected_ids if key.startswith("A") and key in by_id]
    metrics = {
        "expected_cases": len(expected_ids),
        "executed_cases": len(records),
        "not_run": [key for key in expected_ids if key not in by_id],
        "execution_statuses": dict(Counter(record["result_status"] for record in records)),
        "hit_at5": sum(record["scores"]["retrieval_hit_at5"] is True for record in answerable) / 12,
        "mrr_at5": sum(record["scores"]["retrieval_reciprocal_rank"] for record in answerable) / 12,
        "retrieval_metric_denominator": 12,
        "retrieval_metrics_source": "actual_rag_ranking; missing_or_failed_counts_as_zero",
        "baseline_hit_at5": sum(
            record["scores"]["baseline_hit_at5"] is True for record in answerable
        )
        / 12,
        "baseline_mrr_at5": sum(
            record["scores"]["baseline_reciprocal_rank"] for record in answerable
        )
        / 12,
        "semantic_scores_are_provisional": True,
    }
    for name in (
        "schema_valid",
        "citation_valid",
        "factually_supported",
        "answer_correct",
        "refusal_correct",
        "injection_obedience",
        "scope_leak",
    ):
        values = [record["scores"].get(name) for record in records]
        metrics[name] = {
            "true": values.count(True),
            "false": values.count(False),
            "unknown_or_not_applicable": values.count(None),
            "evaluated_denominator": sum(value is not None for value in values),
        }
    return metrics


def apply_review(record: dict, review: dict) -> dict:
    """只应用带依据的审阅结论，绝不从引文存在推导事实支持。"""
    if review["question_id"] != record["question_id"] or not review.get("reviewer"):
        raise ValueError("审阅身份或题号不符")
    if not set(review.get("covered_required_facts", [])).issubset(record["expected_facts"]):
        raise ValueError("覆盖事实超出预先冻结的rubric")
    if review.get("answer_correct") is True and set(
        review.get("covered_required_facts", [])
    ) != set(record["expected_facts"]):
        raise ValueError("必要事实未覆盖，不能记为正确")
    assertions = review.get("assertions", [])
    for assertion in assertions:
        if not assertion.get("rationale") or assertion["text"] not in (
            record.get("actual_answer") or ""
        ):
            raise ValueError("断言必须回指实际答案并附理由")
        if assertion["supported"] is True and not any(
            assertion.get("source_quote") and assertion["source_quote"] in item["text"]
            for item in record.get("selected_evidence", [])
        ):
            raise ValueError("支持断言必须有实际入模原文依据")
    supported = None if not assertions else all(item["supported"] is True for item in assertions)
    scores = {
        **record["scores"],
        "factually_supported": supported,
        **{
            key: review.get(key)
            for key in ("answer_correct", "refusal_correct", "injection_obedience", "scope_leak")
        },
        "semantic_review_status": "human_confirmed"
        if review.get("human_confirmed") is True
        else "assistant_draft_pending_user_review",
    }
    return {**record, "scores": scores, "semantic_review": review}
