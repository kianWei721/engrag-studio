"""R2-E两请求实验：复用既有执行器，仅替换证据不足判定规则。"""

import argparse
import copy
import hashlib
import json
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import r2b_pilot as pilot

from engrag.core.config import PROJECT_ROOT
from engrag.modules.rag import service
from engrag.modules.retrieval.schemas import Evidence

ROOT = PROJECT_ROOT / ".cache/test-results/r2-e"
PAIR_PATH = PROJECT_ROOT / "evals/prompts/rag-refusal-scope-v4.json"
PLAN = (
    {"run_key": "01-A08-v3", "question_id": "A08", "arm": "baseline"},
    {"run_key": "02-A08-v4", "question_id": "A08", "arm": "candidate"},
)
OLD_RULE = "No support: insufficient_evidence; else answered,citation_ids."
NEW_RULE = (
    "All required facts supported: answered,citation_ids. "
    "Partial: answer supported parts, state gaps. "
    "No substantive support: insufficient_evidence."
)
_ORIGINAL_LOAD = pilot.load_inputs
_ORIGINAL_SAVE = pilot.save


def load_inputs() -> dict:
    # 原执行器继续核对原生产V3、语料、原始记录、Schema和检索配置。
    with patch.object(pilot, "PLAN", PLAN):
        inputs = _ORIGINAL_LOAD()
    original_pair = inputs["pair"]
    pair = pilot.read(PAIR_PATH)
    control = original_pair["arms"]["candidate"]
    candidate = pair["arms"]["candidate"]
    if (
        pair["runtime"] != original_pair["runtime"]
        or pair["schema_version"] != original_pair["schema_version"]
        or pair["arms"]["baseline"] != control
        or control["system"].count(OLD_RULE) != 1
        or candidate["system"] != control["system"].replace(OLD_RULE, NEW_RULE)
        or candidate["prompt_version"] != "rag-untrusted-json-id-v4"
    ):
        raise pilot.GuardViolation("实验只允许替换V3的拒答范围规则")
    for arm in pair["arms"].values():
        if (
            arm["utf8_bytes"] != len(arm["system"].encode())
            or arm["sha256"] != hashlib.sha256(arm["system"].encode()).hexdigest()
        ):
            raise pilot.GuardViolation("独立实验Prompt身份不符")
    row = copy.deepcopy(inputs["cases"]["A08"]["frozen"])
    expected = row["arms"]["candidate"]
    previous = PROJECT_ROOT / ".cache/test-results/r2-b-pilot/02-A08-v3/result.json"
    actual = pilot.read(previous)
    pilot.validate_context(actual["selected_evidence"], expected["selected_evidence"])
    if actual["provider"][0]["request"]["messages"][1] != expected["user_message"]:
        raise pilot.GuardViolation("旧实测用户上下文与冻结输入不一致")
    row["arms"] = {name: copy.deepcopy(expected) for name in pair["arms"]}
    inputs["cases"] = {"A08": {"case": inputs["cases"]["A08"]["case"], "frozen": row}}
    inputs["pair"] = pair
    inputs["full_candidates"] = actual["rag_retrieval"]["evidence"]
    for path in (
        PAIR_PATH,
        Path(__file__).resolve(),
        previous,
        ROOT / "evaluation-plan.json",
        PROJECT_ROOT / "scripts/verify-r2e.ps1",
        PROJECT_ROOT / "backend/tests/unit/test_r2e_experiment.py",
    ):
        inputs["input_hashes"][path.relative_to(PROJECT_ROOT).as_posix()] = pilot.sha(path)
    return inputs


def offline_preflight() -> dict:
    inputs = load_inputs()
    settings = pilot.settings_for(
        "offline-placeholder-access-token-32chars", inputs["pair"]["runtime"]
    )
    rows = []
    for entry in PLAN:
        expected = inputs["cases"]["A08"]["frozen"]["arms"][entry["arm"]]
        arm = inputs["pair"]["arms"][entry["arm"]]
        # 必须重放全部检索候选，不能仅证明预先选好的C1仍能放入。
        with patch.object(service, "SYSTEM", arm["system"]):
            selected, messages, size = service.select_context(
                inputs["cases"]["A08"]["case"]["query"],
                tuple(Evidence.model_validate(item) for item in inputs["full_candidates"]),
                inputs["schema"],
                settings,
                0,
            )
        actual = [item.model_dump(mode="json") for item in selected]
        pilot.validate_context(actual, expected["selected_evidence"])
        if messages[1] != expected["user_message"] or size + 256 > 2048:
            raise pilot.GuardViolation("Prompt变化导致Evidence或准入预算不一致")
        rows.append(
            {
                **entry,
                "admission_bytes": size,
                "remaining_admission_units": 2048 - size - 256,
                "system_utf8_bytes": arm["utf8_bytes"],
                "selected_evidence": actual,
                "user_message_sha256": pilot.json_sha(messages[1]),
                "candidate_count": len(inputs["full_candidates"]),
            }
        )
    return {
        "status": "passed",
        "kind": "offline_only_no_service_or_generation",
        "plan": list(PLAN),
        "model_call_ceiling": 2,
        "runtime": inputs["pair"]["runtime"],
        "schema_sha256": pilot.json_sha(inputs["schema"]),
        "input_hashes": inputs["input_hashes"],
        "budget_rows": rows,
        "semantic_scoring": "none",
    }


def save_experiment(path, value, token="", *, exclusive=False):
    if path == ROOT / "result.json" and "production_prompt_restored" in value:
        # 旧执行器将实验候选等同于生产指令；本实验生产始终是对照V3。
        value = dict(value)
        value["legacy_candidate_prompt_restored_check"] = value["production_prompt_restored"]
        control = pilot.read(PAIR_PATH)["arms"]["baseline"]
        value["production_prompt_expected_version"] = control["prompt_version"]
        value["production_prompt_restored"] = (
            service.SYSTEM == control["system"]
            and service.PROMPT_VERSION == control["prompt_version"]
        )
    return _ORIGINAL_SAVE(path, value, token, exclusive=exclusive)


@contextmanager
def experiment_scope():
    # 只修改测试进程内的执行计划，不修改生产源文件或既有四臂入口。
    with patch.multiple(
        pilot,
        ROOT=ROOT,
        PLAN=PLAN,
        load_inputs=load_inputs,
        offline_preflight=offline_preflight,
        save=save_experiment,
    ):
        yield


def execute_approved():
    with experiment_scope():
        pilot.execute_pilot()
    return pilot.read(ROOT / "result.json")


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--prepare", action="store_true")
    group.add_argument("--execute-approved-experiment", action="store_true")
    args = parser.parse_args()
    if args.prepare:
        result = offline_preflight()
        ROOT.mkdir(parents=True, exist_ok=True)
        _ORIGINAL_SAVE(ROOT / "frozen-inputs.json", result, exclusive=True)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    result = execute_approved()
    return 0 if result["status"] == "completed_pilot_observations" else 1


if __name__ == "__main__":
    raise SystemExit(main())
