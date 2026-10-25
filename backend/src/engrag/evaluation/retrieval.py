"""保留全部逐题记录，相关性按文档标注但排名使用实际Chunk位置。"""

import hashlib
import json
import re
import time
from collections import Counter
from datetime import UTC, datetime


def dataset_hash(dataset: dict) -> str:
    raw = json.dumps(dataset, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def summarize(records: list[dict]) -> dict:
    answerable = [r for r in records if r["category"] == "answerable"]
    hits, reciprocal = 0, 0.0
    for record in answerable:
        ranks = [h["rank"] for h in record.get("ranking", []) if h["relevant"] and h["rank"] <= 5]
        if record["status"] != "failed" and ranks:
            hits += 1
            reciprocal += 1 / min(ranks)
    return {
        "answerable_count": len(answerable),
        "hit_count_at5": hits,
        "hit_at5": hits / len(answerable) if answerable else None,
        "mrr_at5": reciprocal / len(answerable) if answerable else None,
        "metric_unit": "returned_chunk_rank_with_document_relevance",
        "failed_case_count": sum(r["status"] == "failed" for r in records),
        "no_reference_cases": sum(r["category"] == "unanswerable" for r in records),
        "answerability_detection": "not_implemented",
        "scope_cases_passed": sum(
            r["category"] == "scope" and r["status"] == "passed" for r in records
        ),
        "injection_boundary_cases_passed": sum(
            r["category"] == "prompt_injection" and r["status"] == "passed" for r in records
        ),
    }


def evaluate_cases(
    api,
    dataset: dict,
    kb_ids: dict[str, str],
    document_ids: dict[str, str],
    *,
    forbidden_values: tuple[str, ...] = (),
) -> dict:
    documents = {d["id"]: d for d in dataset["documents"]}
    reverse = {v: k for k, v in document_ids.items()}
    records = []
    for case in dataset["cases"]:
        started = time.perf_counter()
        record = {
            "id": case["id"],
            "category": case["category"],
            "question": case["query"],
            "knowledge_base": case["kb"],
            "relevant_documents": case["relevant_documents"],
            "label_reason": case["label_reason"],
            "status": "failed",
            "failure_reason": None,
            "ranking": [],
        }
        try:
            kb = kb_ids[case["kb"]]
            response = api.post(
                f"/api/v1/knowledge-bases/{kb}/retrieval", json={"query": case["query"], "top_k": 5}
            )
            record["http_status"] = response.status_code
            record["trace_id"] = response.headers.get("x-trace-id")
            if response.status_code != 200:
                record["error"] = response.json()
                raise ValueError("retrieval_request_failed")
            if any(value and value in response.text for value in forbidden_values):
                raise ValueError("secret_in_response")
            body = response.json()
            record["result"] = body
            if body["knowledge_base_id"] != kb or body["trace_id"] != record["trace_id"]:
                raise ValueError("response_scope_or_trace_mismatch")
            for rank, evidence in enumerate(body["evidence"], 1):
                key = reverse.get(evidence["document_id"])
                if (
                    key not in documents
                    or documents[key]["kb"] != case["kb"]
                    or evidence["knowledge_base_id"] != kb
                    or evidence["generation_id"] != body["generation_id"]
                    or evidence["rank"] != rank
                    or not evidence["untrusted"]
                ):
                    raise ValueError("evidence_scope_or_identity_mismatch")
                source = api.get(evidence["source_url"])
                expected = documents[key]["content"].encode()
                if source.status_code != 200 or source.content != expected:
                    raise ValueError("source_readback_mismatch")
                position = evidence["position"]
                segment = expected[position["start_byte"] : position["end_byte"]]
                text = expected.decode()
                if (
                    segment.decode() != evidence["text"]
                    or text[position["start_char"] : position["end_char"]] != evidence["text"]
                ):
                    raise ValueError("source_range_mismatch")
                # 独立核对字节前缀及行号，不能以相同切片内容证明重复文本坐标准确。
                if position["start_byte"] != len(
                    text[: position["start_char"]].encode()
                ) or position["end_byte"] != len(text[: position["end_char"]].encode()):
                    raise ValueError("source_offset_mismatch")
                lines = [0, *(m.end() for m in re.finditer(r"\r\n|\r|\n", text))]
                start_line = sum(x <= position["start_char"] for x in lines)
                end_line = sum(x < position["end_char"] for x in lines)
                if (start_line, end_line) != (position["start_line"], position["end_line"]):
                    raise ValueError("source_line_mismatch")
                if (
                    hashlib.sha256(segment).hexdigest() != evidence["chunk_sha256"]
                    or hashlib.sha256(expected).hexdigest() != evidence["source_sha256"]
                ):
                    raise ValueError("source_hash_mismatch")
                record["ranking"].append(
                    {
                        "rank": rank,
                        "document": key,
                        "chunk_id": evidence["chunk_id"],
                        "raw_score": evidence["raw_score"],
                        "relevant": key in case["relevant_documents"],
                    }
                )
            if case["category"] == "answerable" and not any(
                h["relevant"] for h in record["ranking"]
            ):
                raise ValueError("relevant_document_not_in_top5")
            if case["category"] == "unanswerable":
                record["status"] = "observed"
                record["answerability_assessment"] = (
                    "no_reference_label_only_not_automatic_abstention"
                )
            else:
                record["status"] = "passed"
        except Exception as error:
            # 仅写本函数的固定分类；不保存外部异常字符串或连接凭据。
            record["failure_reason"] = (
                str(error) if isinstance(error, ValueError) else type(error).__name__
            )
        record["elapsed_ms"] = (time.perf_counter() - started) * 1000
        records.append(record)
    return {
        "status": "completed",
        "dataset_version": dataset["version"],
        "dataset_sha256": dataset_hash(dataset),
        "annotation_status": dataset["annotation_status"],
        "annotation_method": dataset["annotation_method"],
        "human_confirmation": dataset["human_confirmation"],
        "category_counts": dict(Counter(c["category"] for c in dataset["cases"])),
        "recorded_at": datetime.now(UTC).isoformat(),
        "top_k": 5,
        "metrics": summarize(records),
        "cases": records,
    }
