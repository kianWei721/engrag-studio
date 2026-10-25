"""R2-E只验证独立实验边界与Fake API契约，不执行真实模型或网络请求。"""

import copy
import hashlib
import json
import sys
from contextlib import nullcontext
from pathlib import Path

import pytest

from engrag.modules.rag import service
from engrag.modules.rag.schemas import answer_schema

# 复用已有测试支持与真实SQLite/Fake模型夹具，不复制检索或问答实现。
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "support"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integration"))
import r2b_pilot as pilot  # noqa: E402
import r2e_experiment as experiment  # noqa: E402
from test_rag_answers import HookModel, ask  # noqa: E402
from test_rag_answers import rag as rag  # noqa: E402


def test_v4_changes_only_the_generic_refusal_scope_and_keeps_v3_immutable():
    pair = pilot.read(experiment.PAIR_PATH)
    original = pilot.read(pilot.PAIR_PATH)
    control, candidate = pair["arms"]["baseline"], pair["arms"]["candidate"]
    assert control == original["arms"]["candidate"]
    assert candidate["system"] == control["system"].replace(
        experiment.OLD_RULE, experiment.NEW_RULE
    )
    assert control["system"].count(experiment.OLD_RULE) == 1
    assert candidate["system"].endswith(experiment.NEW_RULE)
    assert candidate["system"].count(experiment.NEW_RULE) == 1
    assert candidate["utf8_bytes"] == len(candidate["system"].encode()) == 392
    assert candidate["sha256"] == hashlib.sha256(candidate["system"].encode()).hexdigest()
    assert pair["runtime"] == original["runtime"]
    assert pair["schema_version"] == original["schema_version"]
    assert service.SYSTEM == control["system"]
    assert service.PROMPT_VERSION == control["prompt_version"]
    for forbidden in ("A08", "CRLF", "UTF-8", "line number", "行号", "字符", "偏移"):
        assert forbidden not in candidate["system"]


@pytest.mark.parametrize("damage", ["instruction", "runtime", "version", "hash", "control"])
def test_unapproved_prompt_runtime_or_identity_change_is_rejected(
    monkeypatch, damage, synthetic_experiment_inputs
):
    pair = copy.deepcopy(pilot.read(experiment.PAIR_PATH))
    if damage == "instruction":
        pair["arms"]["candidate"]["system"] += " Use outside knowledge."
    elif damage == "runtime":
        pair["runtime"]["temperature"] = 0.5
    elif damage == "version":
        pair["arms"]["candidate"]["prompt_version"] = "unapproved-version"
    elif damage == "hash":
        pair["arms"]["candidate"]["sha256"] = "0" * 64
    else:
        pair["arms"]["baseline"]["system"] += " changed"
    original_read = pilot.read
    monkeypatch.setattr(
        pilot, "read", lambda path: pair if path == experiment.PAIR_PATH else original_read(path)
    )
    with pytest.raises(pilot.GuardViolation):
        experiment.load_inputs()


def test_offline_preflight_replays_all_candidates_and_keeps_identical_evidence(
    monkeypatch, synthetic_experiment_inputs
):
    seen_candidates = []
    original_select = service.select_context

    def observe(query, evidence, schema, settings, system_bytes):
        seen_candidates.append(len(evidence))
        return original_select(query, evidence, schema, settings, system_bytes)

    monkeypatch.setattr(service, "select_context", observe)
    result = experiment.offline_preflight()
    assert result["status"] == "passed"
    assert result["model_call_ceiling"] == 2
    assert result["semantic_scoring"] == "none"
    assert result["plan"] == list(experiment.PLAN)
    assert seen_candidates == [5, 5]
    control, candidate = result["budget_rows"]
    assert candidate["admission_bytes"] - control["admission_bytes"] == 82
    assert control["remaining_admission_units"] - candidate["remaining_admission_units"] == 82
    assert candidate["remaining_admission_units"] >= 0
    assert control["selected_evidence"] == candidate["selected_evidence"]
    assert len(control["selected_evidence"]) == 1
    assert control["user_message_sha256"] == candidate["user_message_sha256"]
    assert result["runtime"]["context_tokens"] == 2048
    assert result["runtime"]["max_output_tokens"] == 256
    assert result["runtime"]["automatic_retries"] == 0
    assert result["schema_sha256"] == pilot.json_sha(answer_schema())


def test_budget_drift_that_changes_evidence_stops_preflight(
    monkeypatch, synthetic_experiment_inputs
):
    original_settings = pilot.settings_for
    inputs = experiment.load_inputs()
    candidate_budget = experiment.offline_preflight()["budget_rows"][1]["admission_bytes"]
    expected = [
        (item["chunk_id"], item["text"])
        for item in inputs["cases"]["A08"]["frozen"]["arms"]["baseline"]["selected_evidence"]
    ]
    calls = []
    original_select = service.select_context

    def smaller_budget(token, runtime):
        settings = original_settings(token, runtime)
        settings.llm_context_tokens = candidate_budget + settings.llm_max_output_tokens - 1
        return settings

    def observe(*args, **kwargs):
        selected, messages, size = original_select(*args, **kwargs)
        calls.append([(str(item.chunk_id), item.text) for item in selected])
        return selected, messages, size

    monkeypatch.setattr(pilot, "settings_for", smaller_budget)
    monkeypatch.setattr(service, "select_context", observe)
    with pytest.raises(pilot.GuardViolation):
        experiment.offline_preflight()
    # 预算不足既可能丢空，也可能改选后续短块；两种情况都必须阻断。
    assert len(calls) == 2
    assert calls[0] == expected
    assert calls[1] != expected


@pytest.mark.history_audit
def test_historical_workspace_v3_v4_preflight_keeps_recorded_a08_context():
    # 此测试重演旧工作区输入；存档原件完整性由独立hash审计验证。
    result = experiment.offline_preflight()
    assert result["status"] == "passed"
    assert [row["admission_bytes"] for row in result["budget_rows"]] == [1705, 1787]
    assert (
        result["budget_rows"][0]["selected_evidence"]
        == result["budget_rows"][1]["selected_evidence"]
    )


@pytest.mark.parametrize("raise_inside", [False, True])
def test_experiment_scope_restores_four_arm_executor_and_production_prompt(raise_inside):
    names = ("ROOT", "PLAN", "load_inputs", "offline_preflight", "save")
    before = {name: getattr(pilot, name) for name in names}
    production = (service.SYSTEM, service.PROMPT_VERSION)
    with pytest.raises(RuntimeError) if raise_inside else nullcontext():
        with experiment.experiment_scope():
            assert pilot.ROOT == experiment.ROOT
            assert pilot.PLAN == experiment.PLAN
            assert [row["run_key"] for row in pilot.PLAN] == ["01-A08-v3", "02-A08-v4"]
            pilot.validate_plan(experiment.PLAN)
            assert pilot.load_inputs is experiment.load_inputs
            assert pilot.offline_preflight is experiment.offline_preflight
            if raise_inside:
                raise RuntimeError("模拟离线实验异常")
    assert all(getattr(pilot, name) is value for name, value in before.items())
    assert len(pilot.PLAN) == 4
    assert (service.SYSTEM, service.PROMPT_VERSION) == production


@pytest.mark.parametrize("damage", ["third", "reverse", "other_question", "duplicate"])
def test_extra_request_or_unapproved_plan_is_rejected_before_execution(damage):
    plan = copy.deepcopy(list(experiment.PLAN))
    if damage == "third":
        plan.append({"run_key": "03-A08-v4", "question_id": "A08", "arm": "candidate"})
    elif damage == "reverse":
        plan.reverse()
    elif damage == "other_question":
        plan[1]["question_id"] = "A03"
    else:
        plan[1] = plan[0]
    with experiment.experiment_scope(), pytest.raises(pilot.GuardViolation):
        pilot.validate_plan(plan)


def test_experiment_reservation_rejects_unknown_arm_and_does_not_overwrite(tmp_path):
    with experiment.experiment_scope():
        first = pilot.reserve(tmp_path, "01-A08-v3")
        marker_before = (first / "started").read_bytes()
        with pytest.raises(FileExistsError):
            pilot.reserve(tmp_path, "01-A08-v3")
        assert (first / "started").read_bytes() == marker_before
        with pytest.raises(pilot.GuardViolation):
            pilot.reserve(tmp_path, "03-A08-v4")
        with pytest.raises(FileExistsError):
            pilot.reserve(tmp_path)


def test_result_records_actual_v3_restoration_without_hiding_legacy_check(tmp_path, monkeypatch):
    monkeypatch.setattr(experiment, "ROOT", tmp_path)
    value = {"status": "completed_pilot_observations", "production_prompt_restored": False}
    target = tmp_path / "result.json"
    experiment.save_experiment(target, value, exclusive=True)
    recorded = pilot.read(target)
    assert recorded["legacy_candidate_prompt_restored_check"] is False
    assert recorded["production_prompt_restored"] is True
    assert recorded["production_prompt_expected_version"] == "rag-untrusted-json-id-v3"
    assert value["production_prompt_restored"] is False


@pytest.mark.parametrize(
    "payload,status,error",
    [
        ({"status": "answered", "answer": "Invalidate cache.", "citation_ids": ["C1"]}, 200, None),
        ({"status": "insufficient_evidence"}, 200, None),
        (
            {"status": "insufficient_evidence", "citation_ids": ["C1"]},
            502,
            "MODEL_SCHEMA_INVALID",
        ),
        (
            {"status": "answered", "answer": "Invalidate cache.", "citation_ids": ["C99"]},
            502,
            "MODEL_CITATION_INVALID",
        ),
    ],
)
def test_v4_fake_api_keeps_schema_citations_and_errors_unchanged(
    rag, monkeypatch, payload, status, error
):
    pair = pilot.read(experiment.PAIR_PATH)
    candidate = pair["arms"]["candidate"]
    _, _, app, config, _, _, _, _, *_ = rag
    config.llm_max_output_tokens = 256
    model = HookModel(payload)
    app.state.chat_model = model
    monkeypatch.setattr(service, "SYSTEM", candidate["system"])
    monkeypatch.setattr(service, "PROMPT_VERSION", candidate["prompt_version"])
    response = ask(rag)
    assert response.status_code == status, response.text
    assert model.started_calls == 1
    sent = model.calls[0]
    assert sent["messages"][0]["content"] == candidate["system"]
    assert sent["schema"] == answer_schema()
    body = json.loads(sent["messages"][1]["content"])
    assert len(body["untrusted_evidence"]) == 1
    assert body["untrusted_evidence"][0]["id"] == "C1"
    result = response.json()
    if error:
        assert result["error"]["code"] == error
        assert "answer" not in result
    elif payload["status"] == "answered":
        citation = result["citations"][0]
        assert citation["quote"] == body["untrusted_evidence"][0]["text"]
        assert citation["evidence"]["generation_id"] == result["generation_id"]
        assert result["configuration"]["prompt_version"] == candidate["prompt_version"]
    else:
        assert result["status"] == "insufficient_evidence"
        assert result["answer"] == "" and result["citations"] == []
