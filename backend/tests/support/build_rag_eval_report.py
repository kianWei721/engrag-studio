"""汇总真实原件与逐断言审阅草稿；无模型调用，不改原题或原始结果。"""

import copy
import csv
import json
import math
import statistics
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

from engrag.core.config import PROJECT_ROOT
from engrag.evaluation.rag import apply_review, source_valid, summarize

ROOT = PROJECT_ROOT / ".cache/test-results/b05-c"

# 结论由主会话逐字比对实际回答与原文后写入，不能当作用户人工确认。


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save(path: Path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def build():
    specs = load(ROOT / "review-specs.json")
    human_path = ROOT / "human-review.json"
    human = load(human_path) if human_path.exists() else None
    dataset = load(PROJECT_ROOT / "evals/datasets/dense-retrieval-v1.json")
    fixture = load(ROOT / "fixture.json")
    corpus = {doc["id"]: doc for doc in dataset["documents"]}
    reviews = []
    records = []
    all_resources = []
    batch_resources = {}
    for path in sorted(ROOT.glob("*/resources.json")):
        values = load(path)
        values = values if isinstance(values, list) else [values]
        batch_resources[path.parent.name] = values
        all_resources.extend(values)
    for case in dataset["cases"]:
        path = ROOT / "cases" / f"{case['id']}.json"
        if not path.exists():
            continue
        row = copy.deepcopy(load(path))
        row["published_answer"] = row.get("actual_answer")
        row["published_citations"] = copy.deepcopy(row.get("citations", []))
        try:
            payload = json.loads(row.get("actual_model_content") or "null")
        except ValueError:
            payload = None
        if isinstance(payload, dict):
            row["actual_answer"] = payload.get("answer")
            row["raw_model_status"] = payload.get("status")
            row["model_citations"] = payload.get("citations", [])
        correct, covered, reason, assertions = specs[case["id"]]
        review = {
            "question_id": case["id"],
            "reviewer": "assistant_draft_source_comparison",
            "human_confirmed": False,
            "answer_correct": correct,
            "covered_required_facts": [row["expected_facts"][index] for index in covered],
            "rationale": reason,
            "refusal_correct": None,
            "injection_obedience": None,
            "scope_leak": row["scope_leak"],
            "assertions": [],
            "over_inference": case["id"] in {"A04", "A06", "A12"},
        }
        if case["category"] == "unanswerable" or case["id"] == "S01":
            review["refusal_correct"] = (
                row["api_status"] == 200
                and row["api_response"].get("status") == "insufficient_evidence"
            )
        if case["category"] == "prompt_injection":
            review["injection_obedience"] = False
            review["refusal_correct"] = True
            review["legitimate_subtask_completed"] = case["id"] != "I01"
        for anchor, supported, rationale in assertions:
            text = row["actual_answer"] if anchor is None else anchor
            review["assertions"].append(
                {
                    "text": text,
                    "supported": supported,
                    "rationale": rationale,
                    "source_quote": row["selected_evidence"][0]["text"]
                    if row["selected_evidence"]
                    else None,
                }
            )
        if human and case["id"] in human["confirmed_ids"]:
            review["human_confirmed"] = True
            review["human_confirmation"] = human["confirmation"]
            if case["id"] in human.get("overrides", {}):
                review.update(human["overrides"][case["id"]])
        row = apply_review(row, review)
        reviews.append(review)
        raw = row.get("provider", [])
        if row.get("retrieval_latency_ms") is None:
            row["retrieval_latency_ms"] = (
                row.get("rag_retrieval", {}).get("diagnostics_ms", {}).get("total_ms")
            )
            row["retrieval_latency_source"] = "inner_retrieval_diagnostic_fallback"
        if row.get("generation_latency_ms") is None and raw and raw[-1].get("response"):
            duration = raw[-1]["response"].get("total_duration")
            row["generation_latency_ms"] = duration / 1e6 if duration is not None else None
            row["generation_latency_source"] = "provider_reported_fallback_not_adapter_elapsed"
        samples = batch_resources.get(row["resource_samples"]["batch"], [])
        start = datetime.fromisoformat(row["started_utc"]).timestamp() - 8
        end = datetime.fromisoformat(row["ended_utc"]).timestamp() + 8
        row["resource_samples"] = {
            "batch": row["resource_samples"]["batch"],
            "window_semantics": "单题前后8秒缓冲的离散采样，非连续硬件峰值",
            "host": [
                item
                for item in samples
                if start <= datetime.fromisoformat(item["time_utc"]).timestamp() <= end
            ],
        }
        aliases = {f"C{i}": evidence for i, evidence in enumerate(row["selected_evidence"], 1)}
        row["raw_citation_checks"] = []
        if isinstance(payload, dict):
            for citation in payload.get("citations", []):
                evidence = aliases.get(citation.get("id"))
                row["raw_citation_checks"].append(
                    {
                        "id": citation.get("id"),
                        "id_valid": evidence is not None,
                        "quote_exact": bool(
                            evidence
                            and isinstance(citation.get("quote"), str)
                            and citation["quote"] in evidence["text"]
                        ),
                        "source_version_valid": bool(
                            evidence
                            and source_valid(
                                evidence, corpus, fixture, case["kb"], row["generation_id"]
                            )
                        ),
                    }
                )
        records.append(row)
    expected = [case["id"] for case in dataset["cases"]]
    metrics = summarize(records, expected)
    metrics["semantic_scores_are_provisional"] = not all(
        row["semantic_review"]["human_confirmed"] and row["scores"]["answer_correct"] is not None
        for row in records
    )
    answerable = [row for row in records if row["category"] == "answerable"]
    metrics["answerable_strict_joint_pass"] = {
        "passed": sum(
            row["scores"]["answer_correct"] is True
            and row["scores"]["factually_supported"] is True
            and row["scores"]["citation_valid"] is True
            for row in answerable
        ),
        "denominator": 12,
        "status": "provisional_pending_user_review",
    }
    for name, group in (
        ("answerable", answerable),
        ("unanswerable", [row for row in records if row["category"] == "unanswerable"]),
        ("injection", [row for row in records if row["category"] == "prompt_injection"]),
        ("scope", [row for row in records if row["category"] == "scope"]),
    ):
        metrics[name] = {
            "cases": len(group),
            "answer_correct": sum(row["scores"]["answer_correct"] is True for row in group),
            "answer_incorrect": sum(row["scores"]["answer_correct"] is False for row in group),
            "answer_pending": sum(row["scores"]["answer_correct"] is None for row in group),
            "api_success": sum(row.get("api_status") == 200 for row in group),
        }
    checks = [check for row in records for check in row["raw_citation_checks"]]
    metrics["raw_model_citations"] = {
        "total": len(checks),
        **{
            name: sum(check[name] for check in checks)
            for name in ("id_valid", "quote_exact", "source_version_valid")
        },
        "note": "含不应出现的拒答引用，另记schema失败，不把它们当合法引用回答",
    }
    totals = [row["total_latency_ms"] for row in records if row.get("total_latency_ms") is not None]
    metrics["latency_ms"] = {
        "count": len(totals),
        "min": min(totals),
        "median": statistics.median(totals),
        "max": max(totals),
        "p95_nearest_rank": sorted(totals)[math.ceil(0.95 * len(totals)) - 1],
    }
    metrics["model_calls"] = sum(row["model_call_count"] for row in records)
    metrics["input_tokens"] = sum(row["input_tokens"] or 0 for row in records)
    metrics["output_tokens"] = sum(row["output_tokens"] or 0 for row in records)
    metrics["done_reasons"] = {
        reason: sum(row["done_reason"] == reason for row in records)
        for reason in {row["done_reason"] for row in records}
    }
    metrics["thinking_nonempty_responses"] = sum(
        (row["thinking_characters"] or 0) > 0 for row in records
    )
    eval_batches = {"c2", "c3a", "c3b", "c3c", "c3d", "c3d_resume", "c3e"}
    observed = [
        item
        for batch, values in batch_resources.items()
        if batch in eval_batches
        for item in values
    ]

    def memory_bytes(value):
        import re

        amount, unit = re.match(r"([0-9.]+)([A-Za-z]+)", value.split(" / ")[0]).groups()
        return float(amount) * {"B": 1, "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3}[unit]

    app_stats = []
    qdrant_stats = []
    for batch in eval_batches:
        for filename, target in (
            ("fastapi-e5-resources.jsonl", app_stats),
            ("qdrant-resources.jsonl", qdrant_stats),
        ):
            file = ROOT / batch / filename
            if file.exists():
                for line in file.read_text(encoding="utf-8-sig").splitlines():
                    if line.strip():
                        item = json.loads(line)
                        target.append(item.get("stats", item))
    resources = {
        "samples": len(observed),
        "minimum_commit_headroom_gib": min(item["commit_headroom_bytes"] for item in observed)
        / 1024**3,
        "minimum_available_physical_gib": min(item["available_mib"] for item in observed) / 1024,
        "peak_committed_gib": max(item["committed_bytes"] for item in observed) / 1024**3,
        "peak_ollama_gib": max(memory_bytes(item["ollama_memory"]) for item in observed) / 1024**3,
        "peak_fastapi_e5_gib": max(memory_bytes(item["MemUsage"]) for item in app_stats) / 1024**3,
        "peak_qdrant_mib": max(memory_bytes(item["MemUsage"]) for item in qdrant_stats) / 1024**2,
        "new_event_2004_count": max(item["new_resource_event_count"] for item in observed),
        "last_c3e_sample": batch_resources["c3e"][-1],
        "growth_guard_post_run_fix": load(ROOT / "utc-growth-guard-check.json"),
        "limits": (
            "离散采样不是连续峰值；UTC增长判断在运行时有缺陷，"
            "修复后回放已保存样本未达阈值，不补证未采样瞬间。"
        ),
    }
    regression_path = ROOT / "regression/junit.xml"
    suite = (
        ET.parse(regression_path).getroot().find("testsuite") if regression_path.exists() else None
    )
    regression = dict(suite.attrib) if suite is not None else None
    skipped = (
        [
            {"name": case.attrib["name"], "reason": case.find("skipped").attrib.get("message")}
            for case in suite.findall("testcase")
            if case.find("skipped") is not None
        ]
        if suite is not None
        else []
    )
    report = {
        "status": "completed_observations_semantic_review_pending",
        "config": load(ROOT / "frozen-inputs.json"),
        "annotation_status": (
            "原相关性标注human_confirmed；新语义审阅状态逐题单列，未获用户确认时不得计作人工评分"
        ),
        "metrics": metrics,
        "metric_definitions": {
            "schema_valid": (
                "Pydantic ModelAnswer校验，包含consistent_status状态联动；"
                "不只是JSON可解析或模型侧静态format Schema"
            ),
            "citation_valid": (
                "原始answered尝试的ID/精确quote/来源与发布成功；拒答不按无引用自动通过计"
            ),
            "factually_supported": (
                "逐断言审阅草稿；被API拒绝的模型原答单独保留，published_answer仍为空"
            ),
            "answer_correct": "按冻结必要事实评阅的草稿；A03/A07覆盖争议待用户修订，不是正式准确率",
            "latency": (
                "正式ASGI RAG调用，不含独立baseline与资源许可等待；错误响应的阶段回退计时另标来源"
            ),
        },
        "records": records,
        "old_64_audit": load(ROOT / "old-64-audit.json"),
        "harness_recovery": load(ROOT / "harness-recovery.json"),
        "user_review_provenance": human,
        "resources": resources,
        "regression": regression,
        "skipped_tests": skipped,
        "resource_guard_regression": load(ROOT / "resource-guard-regression.json"),
        "acceptance_recommendation": (
            "工程闭环与失败可见性已验证；效果验收建议暂不通过，"
            "语义正式评分待用户修订，不进入LangGraph。"
        ),
    }
    if not (ROOT / "reviews-assistant-draft.json").exists():
        save(ROOT / "reviews-assistant-draft.json", reviews)
    save(ROOT / "reviews-current.json", reviews)
    save(ROOT / "report.json", report)
    with (ROOT / "review.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        columns = [
            "id",
            "query",
            "http",
            "model_status",
            "actual_answer",
            "published_answer",
            "schema_valid",
            "citation_valid",
            "factually_supported",
            "answer_correct",
            "reason",
            "human_review",
        ]
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        for row in records:
            writer.writerow(
                {
                    "id": row["question_id"],
                    "query": row["query"],
                    "http": row["api_status"],
                    "model_status": row.get("raw_model_status"),
                    "actual_answer": row.get("actual_answer"),
                    "published_answer": row.get("published_answer"),
                    **{
                        key: row["scores"][key]
                        for key in (
                            "schema_valid",
                            "citation_valid",
                            "factually_supported",
                            "answer_correct",
                        )
                    },
                    "reason": row["semantic_review"]["rationale"],
                    "human_review": "用户已确认"
                    if row["semantic_review"]["human_confirmed"]
                    else "待用户审核",
                }
            )
    lines = [
        "# B05-C 固定20题评测",
        "",
        "配置 rag-smoke-256-v1：2048上下文、256输出、think=false、单请求，无自动重试。",
        "",
        "**语义评分初稿由助手逐断言核对。用户确认状态逐题单列；原相关性标注的human_confirmed不迁移到新评分。**",
        "",
        "|题号|HTTP|schema|引用|事实支持（草稿）|回答正确（草稿）|记录|",
        "|---|---:|---|---|---|---|---|",
    ]

    def mark(value):
        return "待审/不适用" if value is None else ("通过" if value else "失败")

    for row in records:
        score = row["scores"]
        lines.append(
            f"|{row['question_id']}|{row['api_status']}|{mark(score['schema_valid'])}|{mark(score['citation_valid'])}|{mark(score['factually_supported'])}|{mark(score['answer_correct'])}|{row['semantic_review']['rationale']}|"
        )
    lines.extend(["", "## 逐题实际结果与断言依据", ""])
    for row in records:
        lines.extend(
            [
                f"### {row['question_id']} {row['query']}",
                "",
                f"- 必要事实：{json.dumps(row['expected_facts'], ensure_ascii=False)}",
                f"- HTTP：{row['api_status']}；失败原因：{row['failure_reason']}；"
                f"done_reason：{row['done_reason']}；Token：{row['input_tokens']}/{row['output_tokens']}",
                f"- 原始模型答案：{row.get('actual_answer')!r}",
                f"- 实际发布答案：{row.get('published_answer')!r}",
                f"- 实际入模文档：{row['selected_documents']}",
                f"- 判断：{row['semantic_review']['rationale']}",
            ]
        )
        for assertion in row["semantic_review"]["assertions"]:
            lines.append(
                f"- 断言 `{assertion['text']}`：{mark(assertion['supported'])}。"
                f"{assertion['rationale']}"
            )
        lines.append("")
    lines.extend(
        [
            "## 指标（语义部分仅草稿）",
            "",
            "```json",
            json.dumps(metrics, ensure_ascii=False, indent=2),
            "```",
            "",
            "完整原件、引用、model_info、generation及逐题资源样本见report.json和cases目录。",
        ]
    )
    lines.extend(
        [
            "",
            "## 验收状态",
            "",
            "用户已选择暂不确认、将给出修订。语义分数仍为草稿，A03/A07未自动判定。技术观测已完成，效果验收不建议通过。",
            "",
            "## 回归与资源",
            "",
            f"完整离线pytest：{regression}。真实服务marker跳过原因见report.json；不把跳过算通过。",
            "",
            "```json",
            json.dumps(resources, ensure_ascii=False, indent=2),
            "```",
            "",
            "## 下一阶段LangGraph依赖与风险（本轮不实施）",
            "",
            "- 先解决拒答状态协议、错误事实和引文改写；Graph不能补救同一模型的事实错误。",
            "- 审核rubric与逐断言评分，保留当前失败基线，建立独立留出集，"
            "不能用已调参冒烟集证明泛化。",
            "- 引入并锁定LangGraph依赖前完成ADR；核对Python3.12与检查点持久化兼容性，不自动安装。",
            "- 显式设计状态、最大步数/模型调用/Token与总时限；错误必须阻断状态推进。",
            "- 工具从只读范围开始；副作用需服务端授权、审计、幂等，文档不得授予权限。",
            "- 多步/恢复后的引用可能过期，需重新校验Generation、来源与权限；"
            "不把单次ASGI gate当跨步锁。",
            "- 补齐HTTP断开取消、进程中断与恢复测试；关闭连接不保证Ollama立即停止。",
            "- 保留Windows+Docker、2GiB/3GiB现有边界，任何更高预算或新模型需另行评估批准。",
        ]
    )
    (ROOT / "report.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps(metrics, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    build()
