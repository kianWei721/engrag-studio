"""R2-F只改变原文展示边界，复用来源保护、正式API及两请求守卫。"""

import argparse
import copy
import hashlib
import json
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import r2b_pilot as pilot
import r2e_experiment as previous

from engrag.core.config import PROJECT_ROOT
from engrag.modules.rag import service
from engrag.modules.retrieval.schemas import Evidence

ROOT = PROJECT_ROOT / ".cache/test-results/r2-f"
PAIR_PATH = PROJECT_ROOT / "evals/prompts/rag-evidence-layout-v1.json"
PLAN = (
    {"run_key": "01-A08-raw", "question_id": "A08", "arm": "baseline"},
    {"run_key": "02-A08-boundaries", "question_id": "A08", "arm": "candidate"},
)
MODES = {"baseline": "raw", "candidate": "boundaries"}
BOUNDARY_CHARS = "，。；,;!?！？"
POLICY_VERSION = "source-clause-linebreaks-v1"
_MESSAGES = service.messages_for
_RESERVE = pilot.reserve


def text_sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def render_source(text: str, mode: str) -> dict:
    if not isinstance(text, str) or mode not in MODES.values():
        raise pilot.GuardViolation("原文或展示模式无效")
    spans = []
    cursor = 0
    if mode == "boundaries":
        for index, char in enumerate(text):
            if char in BOUNDARY_CHARS and index + 1 < len(text) and text[index + 1] not in "\r\n":
                spans.extend((("source", text[cursor : index + 1]), ("boundary", "\n")))
                cursor = index + 1
    if cursor < len(text) or not spans:
        spans.append(("source", text[cursor:]))
    parts = []
    source_char = source_byte = rendered_char = rendered_byte = 0
    for kind, value in spans:
        source_length = len(value) if kind == "source" else 0
        source_bytes = len(value.encode()) if kind == "source" else 0
        parts.append(
            {
                "kind": kind,
                "text": value,
                "source_start_char": source_char,
                "source_end_char": source_char + source_length,
                "source_start_byte": source_byte,
                "source_end_byte": source_byte + source_bytes,
                "rendered_start_char": rendered_char,
                "rendered_end_char": rendered_char + len(value),
                "rendered_start_byte": rendered_byte,
                "rendered_end_byte": rendered_byte + len(value.encode()),
            }
        )
        source_char += source_length
        source_byte += source_bytes
        rendered_char += len(value)
        rendered_byte += len(value.encode())
    rendered = "".join(part["text"] for part in parts)
    return {
        "mode": mode,
        "policy_version": POLICY_VERSION,
        "original_sha256": text_sha(text),
        "rendered_sha256": text_sha(rendered),
        "rendered_text": rendered,
        "parts": parts,
    }


def unwrap_source(presentation: dict, expected_text: str | None = None) -> str:
    try:
        restored = "".join(p["text"] for p in presentation["parts"] if p["kind"] == "source")
        canonical = render_source(restored, presentation["mode"])
        # 重建后比较整份映射，插入内容、连续范围和UTF-8坐标都不能被任意替换。
        if pilot.json_sha(canonical) != pilot.json_sha(presentation) or (
            expected_text is not None and restored != expected_text
        ):
            raise ValueError("展示结构与可信原文不一致")
        return restored
    except (KeyError, TypeError, ValueError, UnicodeError):
        raise pilot.GuardViolation("原文展示不可逆或位置/哈希被修改") from None


def make_messages(query: str, selected: tuple[Evidence, ...], mode: str) -> list[dict]:
    messages = _MESSAGES(query, selected)
    body = json.loads(messages[1]["content"])
    for item, evidence in zip(body["untrusted_evidence"], selected, strict=True):
        presentation = render_source(evidence.text, mode)
        unwrap_source(presentation, evidence.text)
        item["text"] = presentation["rendered_text"]
    messages[1]["content"] = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    return messages


def load_inputs() -> dict:
    inputs = previous.load_inputs()
    original_control = inputs["pair"]["arms"]["baseline"]
    pair = pilot.read(PAIR_PATH)
    if (
        pair["runtime"] != inputs["pair"]["runtime"]
        or pair["schema_version"] != inputs["pair"]["schema_version"]
        or pair["boundary_policy"]
        != {
            "version": POLICY_VERSION,
            "after": BOUNDARY_CHARS,
            "insert": "\n",
            "skip_followed_by": "\r\n",
        }
        or pair["arms"]
        != {name: {**original_control, "presentation": mode} for name, mode in MODES.items()}
    ):
        raise pilot.GuardViolation("只能改变中性边界，系统指令或运行配置不能改变")
    row = copy.deepcopy(inputs["cases"]["A08"]["frozen"])
    expected = copy.deepcopy(row["arms"]["baseline"])
    selected = tuple(Evidence.model_validate(x) for x in expected["selected_evidence"])
    row["arms"] = {}
    for name, mode in MODES.items():
        arm = copy.deepcopy(expected)
        arm["user_message"] = make_messages(
            inputs["cases"]["A08"]["case"]["query"], selected, mode
        )[1]
        arm["presentation_audit"] = [render_source(x.text, mode) for x in selected]
        row["arms"][name] = arm
    inputs["cases"]["A08"]["frozen"] = row
    inputs["pair"] = pair
    for path in (
        PAIR_PATH,
        Path(__file__).resolve(),
        ROOT / "evaluation-plan.json",
        PROJECT_ROOT / "scripts/verify-r2f.ps1",
        PROJECT_ROOT / "backend/tests/unit/test_r2f_evidence_layout.py",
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
        mode = MODES[entry["arm"]]
        expected = inputs["cases"]["A08"]["frozen"]["arms"][entry["arm"]]
        with patch.object(
            service, "messages_for", lambda q, s, mode=mode: make_messages(q, s, mode)
        ):
            selected, messages, size = service.select_context(
                inputs["cases"]["A08"]["case"]["query"],
                tuple(Evidence.model_validate(x) for x in inputs["full_candidates"]),
                inputs["schema"],
                settings,
                0,
            )
        actual = [x.model_dump(mode="json") for x in selected]
        pilot.validate_context(actual, expected["selected_evidence"])
        if messages[1] != expected["user_message"] or messages[0]["content"] != service.SYSTEM:
            raise pilot.GuardViolation("实际消息与冻结展示不一致")
        if size + settings.llm_max_output_tokens > settings.llm_context_tokens:
            raise pilot.GuardViolation("原上下文预算不足，不改变证据或预算")
        rows.append(
            {
                **entry,
                "presentation": mode,
                "candidate_count": len(inputs["full_candidates"]),
                "admission_bytes": size,
                "remaining_admission_units": 2048 - size - 256,
                "selected_evidence": actual,
                "messages": messages,
                "messages_sha256": pilot.json_sha(messages),
                "presentation_audit": expected["presentation_audit"],
            }
        )
    if rows[0]["selected_evidence"] != rows[1]["selected_evidence"]:
        raise pilot.GuardViolation("两组原始Evidence身份或顺序不同")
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


@contextmanager
def experiment_scope():
    active = {"mode": None}

    def reserve(root, run_key=None):
        target = _RESERVE(root, run_key)
        if run_key is not None:
            entry = next(x for x in PLAN if x["run_key"] == run_key)
            active["mode"] = MODES[entry["arm"]]
        return target

    def messages(query, selected):
        if active["mode"] is None:
            raise pilot.GuardViolation("未绑定获批实验臂，不构造模型输入")
        return make_messages(query, selected, active["mode"])

    # 作用域限于私有TestClient；执行器每次只运行一个臂，不改变生产源文件。
    with (
        patch.multiple(
            pilot,
            ROOT=ROOT,
            PLAN=PLAN,
            load_inputs=load_inputs,
            offline_preflight=offline_preflight,
            reserve=reserve,
        ),
        patch.object(service, "messages_for", messages),
    ):
        yield


def execute_approved() -> dict:
    with experiment_scope():
        return pilot.execute_pilot()


def main() -> int:
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--prepare", action="store_true")
    group.add_argument("--execute-approved-experiment", action="store_true")
    args = parser.parse_args()
    if args.prepare:
        result = offline_preflight()
        ROOT.mkdir(parents=True, exist_ok=True)
        pilot.save(ROOT / "frozen-inputs.json", result, exclusive=True)
        print(
            json.dumps(
                {
                    "status": "passed",
                    "model_call_ceiling": 2,
                    "budgets": [x["admission_bytes"] for x in result["budget_rows"]],
                }
            )
        )
        return 0
    result = execute_approved()
    return 0 if result["status"] == "completed_pilot_observations" else 1


if __name__ == "__main__":
    raise SystemExit(main())
