"""仅用合成上下文和MockTransport检查四臂守卫，不执行真实检索或模型。"""

import asyncio
import copy
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from engrag.evaluation.observation import RecordingTransport, export_records
from engrag.modules.rag.schemas import answer_schema

# 项目测试支持脚本只加入当前测试进程的导入路径。
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "support"))
from r2b_pilot import (  # noqa: E402
    PLAN,
    GuardTransport,
    GuardViolation,
    guard_request,
    offline_preflight,
    reserve,
    validate_context,
    validate_permit,
    validate_plan,
    verify_frozen,
)


def request_fixture():
    selected = [
        {
            "knowledge_base_id": "public-kb",
            "generation_id": "fixed-generation",
            "document_id": "document",
            "revision_id": "revision",
            "chunk_id": "chunk",
            "chunk_set_id": "chunk-set",
            "position": {"start_char": 0, "end_char": 6},
            "text": "Source",
            "chunk_sha256": "a" * 64,
            "source_sha256": "b" * 64,
            "raw_score": 0.7,
        }
    ]
    user = {
        "role": "user",
        "content": json.dumps(
            {"question": "Synthetic query", "untrusted_evidence": [{"id": "C1", "text": "Source"}]}
        ),
    }
    frozen = {"selected_evidence": selected, "user_message": user}
    arm, runtime, schema = {"system": "Frozen system"}, {"model": "qwen3:1.7b"}, answer_schema()
    permit = {
        "nonce": "nonce",
        "run_key": "01-A08-v2",
        "allowed": True,
        "time_utc": datetime.now(UTC).isoformat(),
        "sample": {},
    }
    payload = {
        "model": runtime["model"],
        "messages": [{"role": "system", "content": arm["system"]}, user],
        "format": schema,
        "options": {
            "temperature": 0,
            "seed": 0,
            "num_ctx": 2048,
            "num_predict": 256,
            "num_thread": 2,
        },
        "think": False,
        "stream": False,
        "truncate": False,
        "shift": False,
        "keep_alive": "60s",
    }
    return selected, frozen, arm, runtime, schema, permit, payload


def check_from_fixture(parts):
    selected, frozen, arm, runtime, schema, permit, _ = parts
    return lambda payload: guard_request(
        payload, selected, frozen, arm, runtime, schema, permit, "01-A08-v2", "nonce"
    )


def test_plan_is_exactly_four_approved_arms_with_counterbalanced_pair_order():
    validate_plan(PLAN)
    assert [row["question_id"] for row in PLAN] == ["A08", "A08", "A03", "A03"]
    assert [row["arm"] for row in PLAN] == ["baseline", "candidate", "candidate", "baseline"]


@pytest.mark.parametrize("damage", ["reverse", "fifth", "a12", "duplicate"])
def test_changed_order_extra_arm_or_unapproved_question_is_rejected(damage):
    plan = copy.deepcopy(list(PLAN))
    if damage == "reverse":
        plan.reverse()
    elif damage == "fifth":
        plan.append({"run_key": "05-A12-v3", "question_id": "A12", "arm": "candidate"})
    elif damage == "a12":
        plan[0]["question_id"] = "A12"
    else:
        plan[1] = plan[0]
    with pytest.raises(GuardViolation):
        validate_plan(plan)


def test_context_allows_score_measurement_drift_but_keeps_source_identity():
    selected, frozen, *_ = request_fixture()
    actual = copy.deepcopy(selected)
    actual[0]["raw_score"] = 0.70000001
    validate_context(actual, frozen["selected_evidence"])


@pytest.mark.parametrize(
    "field",
    [
        "knowledge_base_id",
        "generation_id",
        "document_id",
        "revision_id",
        "chunk_id",
        "chunk_set_id",
        "text",
        "chunk_sha256",
        "source_sha256",
        "position",
    ],
)
def test_any_selected_source_difference_is_rejected(field):
    selected, frozen, *_ = request_fixture()
    actual = copy.deepcopy(selected)
    actual[0][field] = {"start_char": 1, "end_char": 7} if field == "position" else "changed"
    with pytest.raises(GuardViolation):
        validate_context(actual, frozen["selected_evidence"])


def test_reordered_context_is_not_accepted_as_same_set_of_chunks():
    selected, *_ = request_fixture()
    second = {**selected[0], "chunk_id": "other-chunk"}
    with pytest.raises(GuardViolation):
        validate_context([second, selected[0]], [selected[0], second])


@pytest.mark.parametrize("age", [20, 21, -1])
def test_stale_or_future_permit_is_rejected(age):
    *_, permit, _ = request_fixture()
    now = datetime.now(UTC)
    permit["time_utc"] = (now - timedelta(seconds=age)).isoformat()
    with pytest.raises(GuardViolation):
        validate_permit(permit, "01-A08-v2", "nonce", now)


@pytest.mark.parametrize(
    "field,value",
    [
        ("nonce", "other"),
        ("run_key", "02-A08-v3"),
        ("allowed", False),
        ("time_utc", "invalid"),
        ("sample", None),
    ],
)
def test_permit_must_be_bound_to_exact_arm_nonce_and_allowed_state(field, value):
    *_, permit, _ = request_fixture()
    permit[field] = value
    with pytest.raises(GuardViolation):
        validate_permit(permit, "01-A08-v2", "nonce")


def test_valid_fresh_request_reuses_exact_schema_prompt_and_budget():
    parts = request_fixture()
    payload = copy.deepcopy(parts[-1])
    check_from_fixture(parts)(payload)
    assert payload == parts[-1]


@pytest.mark.parametrize(
    "change",
    [
        "schema",
        "system",
        "user",
        "context",
        "output",
        "boolean_number",
        "model",
        "think",
        "stream",
        "truncate",
        "shift",
        "keep_alive",
    ],
)
def test_guard_rejects_prompt_schema_or_generation_option_drift(change):
    parts = request_fixture()
    payload = copy.deepcopy(parts[-1])
    if change == "schema":
        payload["format"] = {"type": "object"}
    elif change == "system":
        payload["messages"][0]["content"] += " changed"
    elif change == "user":
        payload["messages"][1]["content"] += " changed"
    elif change == "context":
        payload["options"]["num_ctx"] = 4096
    elif change == "output":
        payload["options"]["num_predict"] = 512
    elif change == "boolean_number":
        payload["options"]["seed"] = False
    elif change in {"think", "stream", "truncate", "shift"}:
        payload[change] = True
    else:
        payload[change] = "unapproved"
    with pytest.raises(GuardViolation):
        check_from_fixture(parts)(payload)


def test_prepared_observation_does_not_mean_request_was_forwarded_after_guard_rejection():
    async def exercise():
        parts = request_fixture()
        inner_calls = []
        guard = GuardTransport(
            httpx.MockTransport(
                lambda request: inner_calls.append(request) or httpx.Response(200, json={})
            ),
            check_from_fixture(parts),
        )
        recorder = RecordingTransport(guard)
        bad = copy.deepcopy(parts[-1])
        bad["messages"][0]["content"] = "changed"
        async with httpx.AsyncClient(base_url="http://localhost", transport=recorder) as client:
            with pytest.raises(GuardViolation):
                await client.post("/api/chat", json=bad)
        observed, _ = export_records(recorder.records, "not-sent-secret")
        assert len(observed) == guard.prepared_chat_calls == 1
        assert observed[0]["request_prepared"] is True
        assert guard.forwarded_chat_calls == len(inner_calls) == 0
        assert guard.violation_type == "GuardViolation"

    asyncio.run(exercise())


def test_only_one_request_is_forwarded_per_arm_even_if_caller_tries_again():
    async def exercise():
        parts = request_fixture()
        inner_calls, checkpoints = [], []
        guard = GuardTransport(
            httpx.MockTransport(
                lambda request: (
                    inner_calls.append(request) or httpx.Response(200, json={"done": True})
                )
            ),
            check_from_fixture(parts),
        )
        recorder = RecordingTransport(guard)
        recorder.on_update = lambda: checkpoints.append(
            (len(recorder.records), guard.forwarded_chat_calls)
        )
        guard.notify = recorder.on_update
        async with httpx.AsyncClient(base_url="http://localhost", transport=recorder) as client:
            response = await client.post("/api/chat", json=parts[-1])
            assert response.status_code == 200
            with pytest.raises(GuardViolation):
                await client.post("/api/chat", json=parts[-1])
        assert checkpoints[0] == (1, 0)
        assert (1, 1) in checkpoints
        assert guard.prepared_chat_calls == len(recorder.records) == 2
        assert guard.forwarded_chat_calls == len(inner_calls) == 1

    asyncio.run(exercise())


def test_checkpoint_failure_is_not_counted_as_forwarded_and_does_not_allow_retry():
    async def exercise():
        parts = request_fixture()
        inner_calls = []

        def failed_checkpoint():
            raise OSError("simulated checkpoint write failure")

        guard = GuardTransport(
            httpx.MockTransport(
                lambda request: inner_calls.append(request) or httpx.Response(200, json={})
            ),
            check_from_fixture(parts),
            failed_checkpoint,
        )
        recorder = RecordingTransport(guard)
        async with httpx.AsyncClient(base_url="http://localhost", transport=recorder) as client:
            with pytest.raises(OSError, match="simulated checkpoint write failure"):
                await client.post("/api/chat", json=parts[-1])
            assert guard.prepared_chat_calls == 1
            assert guard.forwarded_chat_calls == len(inner_calls) == 0
            observed, _ = export_records(recorder.records, "not-sent-secret")
            assert observed[0]["request_prepared"] is True
            assert observed[0]["transport_error_type"] == "OSError"
            # 执行器要求单臂恰好转发一次；零转发必须停止后续，不能伪装成已执行。
            assert guard.forwarded_chat_calls != 1
            # 即使文件系统随后恢复，同一个臂的第二次尝试仍被预算守卫阻断。
            guard.notify = lambda: None
            with pytest.raises(GuardViolation, match="单臂禁止第二次生成"):
                await client.post("/api/chat", json=parts[-1])
        assert guard.prepared_chat_calls == 2
        assert guard.forwarded_chat_calls == len(inner_calls) == 0

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "existing", ["pilot.started", "result.json", "01-A08-v2/started", "01-A08-v2/result.json"]
)
def test_old_batch_or_arm_record_prevents_whole_pilot_rerun(tmp_path, existing):
    path = tmp_path / existing
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("old", encoding="utf-8")
    with pytest.raises(FileExistsError):
        reserve(tmp_path)
    assert path.read_text(encoding="utf-8") == "old"


def test_single_arm_reservation_is_exclusive_and_unknown_arm_is_rejected(tmp_path):
    target = reserve(tmp_path, "01-A08-v2")
    assert (target / "started").exists()
    with pytest.raises(FileExistsError):
        reserve(tmp_path, "01-A08-v2")
    with pytest.raises(GuardViolation):
        reserve(tmp_path, "05-A12-v3")


def test_frozen_inputs_cannot_be_swapped_after_preflight():
    current = {
        "input_hashes": {"file": "a" * 64},
        "schema_sha256": "b" * 64,
        "runtime": {},
        "plan": list(PLAN),
    }
    changed = copy.deepcopy(current)
    changed["input_hashes"]["file"] = "c" * 64
    with pytest.raises(GuardViolation):
        verify_frozen(current, changed)


@pytest.mark.history_audit
def test_historical_workspace_preflight_has_four_frozen_contexts_without_execution():
    result = offline_preflight()
    assert result["status"] == "passed"
    assert result["model_call_ceiling"] == 4
    assert result["plan"] == list(PLAN)
    assert result["semantic_scoring"] == "none"
    assert all("\\" not in key for key in result["input_hashes"])
    assert [row["admission_bytes"] for row in result["budget_rows"]] == [1705, 1705, 1720, 1720]
