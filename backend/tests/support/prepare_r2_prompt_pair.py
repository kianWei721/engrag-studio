"""离线冻结Prompt对照输入，验证只有指令变化；不调用模型或实时检索。"""

import ast
import difflib
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

from engrag.core.config import PROJECT_ROOT, Settings
from engrag.evaluation.rag import source_valid
from engrag.modules.rag import service
from engrag.modules.rag.schemas import answer_schema
from engrag.modules.retrieval.schemas import Evidence


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def without_prompt(source: str) -> str:
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id in {"SYSTEM", "PROMPT_VERSION"}
            for target in node.targets
        ):
            node.value = ast.Constant("PROMPT_ONLY")
    return ast.dump(tree, include_attributes=False)


def main() -> None:
    root = PROJECT_ROOT
    directory = root / ".cache/test-results/r2-a"
    output = directory / "pair-preflight"
    if output.exists():
        raise FileExistsError("不覆盖已冻结的对照预检")
    before = load(directory / "preflight.json")
    pair_path = root / "evals/prompts/rag-prompt-pair-v1.json"
    pair = load(pair_path)
    old_source = (directory / "baseline-service.py").read_text(encoding="utf-8-sig")
    current = root / "backend/src/engrag/modules/rag/service.py"
    if without_prompt(old_source) != without_prompt(current.read_text(encoding="utf-8-sig")):
        raise ValueError("生产修改超出两个Prompt常量")
    for path, digest in before["source_hashes"].items():
        if path != "backend/src/engrag/modules/rag/service.py" and sha(root / path) != digest:
            raise ValueError("契约、检索、预算或评分发生非授权变化")
    if service.SYSTEM != pair["arms"]["candidate"]["system"]:
        raise ValueError("实际Prompt与候选快照不符")
    if service.PROMPT_VERSION != pair["arms"]["candidate"]["prompt_version"]:
        raise ValueError("实际Prompt版本与候选快照不符")
    for arm in pair["arms"].values():
        if (
            len(arm["system"].encode()) != arm["utf8_bytes"]
            or hashlib.sha256(arm["system"].encode()).hexdigest() != arm["sha256"]
        ):
            raise ValueError("Prompt身份校验失败")
    historical = root / ".cache/test-results/b05-c"
    manifest = load(historical / "delivery-manifest.json")
    fixture = load(historical / "fixture.json")
    dataset_path = root / "evals/datasets/dense-retrieval-v1.json"
    dataset = load(dataset_path)
    corpus = {doc["id"]: doc for doc in dataset["documents"]}
    reverse = {value: key for key, value in fixture["document_ids"].items()}
    settings = Settings(llm_context_tokens=2048, llm_max_output_tokens=256)
    rows = []
    for entry in manifest["cases"]:
        case_path = historical / "cases" / f"{entry['question_id']}.json"
        if sha(case_path) != entry["sha256"]:
            raise ValueError("原始回归记录被修改")
        record = load(case_path)
        evidence = tuple(
            Evidence.model_validate(item) for item in record["rag_retrieval"]["evidence"]
        )
        if not all(
            source_valid(
                item.model_dump(mode="json"),
                corpus,
                fixture,
                record["knowledge_base"],
                record["generation_id"],
            )
            for item in evidence
        ):
            raise ValueError("冻结候选Evidence无法回溯公开原文")
        arms = {}
        for name, arm in pair["arms"].items():
            # 只在本次离线同步调用期间替换指令，不建立生产A/B开关或模型请求。
            with patch.object(service, "SYSTEM", arm["system"]):
                selected, messages, size = service.select_context(
                    record["query"], evidence, answer_schema(), settings, 0
                )
            arms[name] = {
                "prompt_version": arm["prompt_version"],
                "prompt_sha256": arm["sha256"],
                "admission_bytes": size,
                "reserved_output_tokens": 256,
                "selected_ids": [str(item.chunk_id) for item in selected],
                "selected_documents": [reverse[str(item.document_id)] for item in selected],
                "selected_evidence": [item.model_dump(mode="json") for item in selected],
                "user_message": messages[1],
                "would_call_model": bool(selected),
            }
        equal = all(
            arms["baseline"][key] == arms["candidate"][key]
            for key in ("admission_bytes", "selected_ids", "selected_evidence", "user_message")
        )
        if not equal:
            raise ValueError("配对上下文发生变化，禁止用作仅Prompt变量的真实实验")
        expected = record["expected_evidence"]
        rows.append(
            {
                "question_id": record["question_id"],
                "knowledge_base_id": fixture["kb_ids"][record["knowledge_base"]],
                "generation_id": record["generation_id"],
                "original_case_sha256": entry["sha256"],
                "query": record["query"],
                "expected_documents": expected,
                "required_documents_selected": set(expected).issubset(
                    arms["baseline"]["selected_documents"]
                )
                if expected
                else None,
                "same_context": equal,
                "arms": arms,
            }
        )
    missing = [row["question_id"] for row in rows if row["required_documents_selected"] is False]
    report = {
        "kind": "offline_frozen_candidate_replay_not_live_retrieval_or_quality_eval",
        "cases": rows,
        "same_context_pairs": sum(row["same_context"] for row in rows),
        "expected_pairs": len(manifest["cases"]),
        "required_evidence_not_selected_in_both_arms": missing,
        "expected_generation_request_ceiling": sum(
            arm["would_call_model"] for row in rows for arm in row["arms"].values()
        ),
        "generation_requests_executed": 0,
        "schema_sha256": hashlib.sha256(
            json.dumps(answer_schema(), sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
        "source_hashes": {
            **before["source_hashes"],
            "prompt_pair": sha(pair_path),
            "candidate_service": sha(current),
            "replay_script": sha(Path(__file__)),
        },
        "scoring": {
            "frozen_rubric_sha256": sha(root / "evals/datasets/rag-smoke-v1-rubric.json"),
            "frozen_review_v2_sha256": sha(root / "evals/reviews/b05-c-review-v2-decisions.json"),
            "interpretation": "必要事实集合与九维规则不变；部分正确不计完整，缺失不移出分母",
        },
        "limits": [
            "同字节数不代表同真实Token数，必须记录供应商实际计数",
            "当前R1基线预算可能排除正确块，不修改题目/标注来掩盖",
            "B05-C旧引用协议不能作为新Prompt实验的因果控制组",
            "只读取开发回归原件，未读取独立留出集",
        ],
    }
    output.mkdir()
    (output / "manifest.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    diff = difflib.unified_diff(
        pair["arms"]["baseline"]["system"].split(". "),
        pair["arms"]["candidate"]["system"].split(". "),
        fromfile=pair["arms"]["baseline"]["prompt_version"],
        tofile=pair["arms"]["candidate"]["prompt_version"],
        lineterm="",
    )
    (output / "prompt.diff").write_text("\n".join(diff) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                key: report[key]
                for key in (
                    "same_context_pairs",
                    "expected_pairs",
                    "required_evidence_not_selected_in_both_arms",
                    "expected_generation_request_ceiling",
                    "generation_requests_executed",
                )
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
