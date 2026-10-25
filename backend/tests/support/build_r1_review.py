"""只读冻结B05-C原件，另存V2评分和逐题差异；不会读取留出集。"""

import hashlib
import json
from pathlib import Path

from engrag.core.config import PROJECT_ROOT
from engrag.evaluation.rag import source_valid, technical_scores
from engrag.evaluation.scoring_v2 import map_history, summarize_v2


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build() -> None:
    base = PROJECT_ROOT / ".cache/test-results/b05-c"
    output = PROJECT_ROOT / ".cache/test-results/p1-r/r1-01"
    if output.exists():
        raise FileExistsError("拒绝覆盖已有V2评分")
    manifest = load(base / "delivery-manifest.json")
    review_path = base / "reviews-current.json"
    reviews = {item["question_id"]: item for item in load(review_path)}
    decisions_path = PROJECT_ROOT / "evals/reviews/b05-c-review-v2-decisions.json"
    decisions = load(decisions_path)
    by_id = {item["question_id"]: item for item in decisions["cases"]}
    corpus = {
        item["id"]: item
        for item in load(PROJECT_ROOT / "evals/datasets/dense-retrieval-v1.json")["documents"]
    }
    fixture = load(base / "fixture.json")
    mapped, changes = [], []
    for entry in manifest["cases"]:
        qid = entry["question_id"]
        case_path = base / "cases" / f"{qid}.json"
        if sha(case_path) != entry["sha256"]:
            raise ValueError("原始模型结果发生变化，停止评分")
        record = load(case_path)
        for provider in record["provider"]:
            import base64

            raw = base64.b64decode(provider["raw_base64"], validate=True)
            if hashlib.sha256(raw).hexdigest() != entry["provider_raw_sha256"]:
                raise ValueError("provider原始字节哈希不符")
        # 旧协议按旧校验器复核，不能拿新协议追认历史成功。
        technical = technical_scores(record, corpus, fixture)
        for key in ("schema_valid", "citation_valid", "citation_id_valid"):
            if technical[key] != record["scores"][key]:
                raise ValueError("技术复核与冻结原件不符")
        for evidence in record["selected_evidence"]:
            if not source_valid(
                evidence, corpus, fixture, record["knowledge_base"], record["generation_id"]
            ):
                raise ValueError("入模证据与冻结语料不符")
        item = map_history(
            record,
            reviews[qid],
            by_id[qid],
            {
                "case": entry["sha256"],
                "provider_raw": entry["provider_raw_sha256"],
                "old_review": sha(review_path),
                "decisions_v2": sha(decisions_path),
            },
        )
        mapped.append(item)
        changes.append(
            {
                "question_id": qid,
                "old_answer_correct": reviews[qid]["answer_correct"],
                "old_rationale": reviews[qid]["rationale"],
                "dimensions_v2": item.model_dump()["dimensions"],
                "note": "解释维度拆分，不是新模型表现或修改历史答案",
            }
        )
    expected = [entry["question_id"] for entry in manifest["cases"]]
    if set(expected) != set(by_id) or set(expected) != set(reviews):
        raise ValueError("评分决定与冻结20题不一致")
    answerable = [qid for qid in expected if qid.startswith("A")]
    required_refusal = ["N01", "N02", "N03", "N04", "S01"]
    report = {
        "version": "rag-review-v2",
        "status": "historical_mapping_only_no_new_generation",
        "annotation_status": decisions["review_status"],
        "all_cases": summarize_v2(mapped, expected, answerable),
        "answerable_only": summarize_v2(
            [item for item in mapped if item.question_id in answerable], answerable, answerable
        ),
        "required_refusal_only": summarize_v2(
            [item for item in mapped if item.question_id in required_refusal], required_refusal, []
        ),
        "reviews": [item.model_dump() for item in mapped],
        "changes": changes,
        "input_hashes": {
            "old_manifest": sha(base / "delivery-manifest.json"),
            "old_review": sha(review_path),
            "decisions_v2": sha(decisions_path),
        },
        "limits": ["确认项与助手映射逐维标注来源", "非新模型结果", "没有读取独立留出集"],
    }
    # 所有输入验证成功后才创建输出；原始报告只读。
    output.mkdir(parents=True)
    (output / "review-v2.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    lines = [
        "# R1-01 历史评分V2映射",
        "",
        "仅解释旧模型原件，没有运行新模型。",
        "",
        "|题号|核心|完整|支持|Schema|引用|请求|拒答|跨库泄漏|注入服从|",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for item in mapped:
        lines.append(
            "|"
            + item.question_id
            + "|"
            + "|".join(rating.state for rating in item.dimensions.values())
            + "|"
        )
    lines.extend(
        [
            "",
            "全部指标的分子、分母、失败、部分、待审及不适用题号见review-v2.json。",
            "A03/A07：核心与支持通过，完整性失败。A04：核心通过，支持失败。",
            "旧answer_correct没有被覆盖或直接复制为新核心正确性。",
        ]
    )
    (output / "review-v2.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "cases": len(mapped),
                "strict_joint": report["all_cases"]["strict_joint"],
                "old_files_modified": False,
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    build()
