"""仅验证原文可逆展示、实验隔离与Fake API，不评判真实模型回答质量。"""

import copy
import hashlib
import json
import sys
from contextlib import nullcontext
from pathlib import Path
from uuid import uuid4

import pytest

from engrag.modules.rag import service
from engrag.modules.rag.schemas import answer_schema
from engrag.modules.retrieval.schemas import Evidence

# 复用已验证的本地夹具与薄执行器，不引入网络或另一套检索实现。
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "support"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integration"))
import r2b_pilot as pilot  # noqa: E402
import r2f_evidence_layout as experiment  # noqa: E402
from test_rag_answers import HookModel, ask  # noqa: E402
from test_rag_answers import rag as rag  # noqa: E402


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@pytest.mark.parametrize(
    "source,rendered",
    [
        ("", ""),
        ("a", "a"),
        ("中文，条件。例外；尾", "中文，\n条件。\n例外；\n尾"),
        ("One, two; three! Four? End.", "One,\n two;\n three!\n Four?\n End."),
        ("甲。\r\n乙；\n丙，丁\r\n", "甲。\r\n乙；\n丙，\n丁\r\n"),
        ("A😀，B🚀。尾", "A😀，\nB🚀。\n尾"),
        ("甲！？乙", "甲！\n？\n乙"),
        ("甲。", "甲。"),
        ("甲。\n", "甲。\n"),
        ("甲。\n\n乙，丙", "甲。\n\n乙，\n丙"),
        ("version 3.14 and x.y", "version 3.14 and x.y"),
    ],
)
def test_boundary_display_is_exact_reversible_and_adds_only_mapped_lf(source, rendered):
    presentation = experiment.render_source(source, "boundaries")
    assert presentation["mode"] == "boundaries"
    assert presentation["rendered_text"] == rendered
    assert presentation["original_sha256"] == digest(source)
    assert presentation["rendered_sha256"] == digest(rendered)
    assert experiment.unwrap_source(presentation, expected_text=source) == source
    assert "".join(part["text"] for part in presentation["parts"]) == rendered
    assert (
        "".join(part["text"] for part in presentation["parts"] if part["kind"] == "source")
        == source
    )
    previous_source_end = previous_rendered_end = 0
    for part in presentation["parts"]:
        assert part["kind"] in {"source", "boundary"}
        start, end = part["source_start_char"], part["source_end_char"]
        display_start, display_end = part["rendered_start_char"], part["rendered_end_char"]
        assert start == previous_source_end
        assert display_start == previous_rendered_end
        assert part["source_start_byte"] == len(source[:start].encode("utf-8"))
        assert part["source_end_byte"] == len(source[:end].encode("utf-8"))
        assert part["rendered_start_byte"] == len(rendered[:display_start].encode("utf-8"))
        assert part["rendered_end_byte"] == len(rendered[:display_end].encode("utf-8"))
        assert part["text"] == rendered[display_start:display_end]
        if part["kind"] == "source":
            assert part["text"] == source[start:end]
        else:
            assert start == end and part["text"] == "\n"
        previous_source_end, previous_rendered_end = end, display_end
    assert previous_source_end == len(source)
    assert previous_rendered_end == len(rendered)


@pytest.mark.parametrize("source", ["", "原文，保留。\r\n下一行😀", "x!? y; z, 1.2\n"])
def test_raw_mode_preserves_source_without_any_added_boundary(source):
    presentation = experiment.render_source(source, "raw")
    assert presentation["rendered_text"] == source
    assert presentation["original_sha256"] == presentation["rendered_sha256"] == digest(source)
    assert all(part["kind"] == "source" for part in presentation["parts"])
    assert experiment.unwrap_source(presentation, expected_text=source) == source


@pytest.mark.parametrize(
    "damage",
    [
        "boundary_text",
        "part_kind",
        "source_text",
        "rendered_text",
        "original_hash",
        "rendered_hash",
        "mode",
        "drop_boundary",
    ],
)
def test_modified_mapping_content_or_hash_is_rejected(damage):
    source = "甲😀，乙。尾"
    presentation = experiment.render_source(source, "boundaries")
    boundary = next(part for part in presentation["parts"] if part["kind"] == "boundary")
    first_source = next(part for part in presentation["parts"] if part["kind"] == "source")
    if damage == "boundary_text":
        boundary["text"] = "\nFact: "
    elif damage == "part_kind":
        boundary["kind"] = "instruction"
    elif damage == "source_text":
        first_source["text"] = first_source["text"].replace("甲", "错")
    elif damage == "rendered_text":
        presentation["rendered_text"] += " additional claim"
    elif damage == "original_hash":
        presentation["original_sha256"] = "0" * 64
    elif damage == "rendered_hash":
        presentation["rendered_sha256"] = "0" * 64
    elif damage == "mode":
        presentation["mode"] = "raw"
    else:
        presentation["parts"].remove(boundary)
    with pytest.raises((pilot.GuardViolation, ValueError)):
        experiment.unwrap_source(presentation, expected_text=source)


@pytest.mark.parametrize(
    "field",
    [
        "source_start_char",
        "source_end_char",
        "source_start_byte",
        "source_end_byte",
        "rendered_start_char",
        "rendered_end_char",
        "rendered_start_byte",
        "rendered_end_byte",
    ],
)
def test_changed_character_or_utf8_coordinate_is_rejected(field):
    source = "甲😀，乙。尾"
    presentation = experiment.render_source(source, "boundaries")
    presentation["parts"][0][field] += 1
    with pytest.raises((pilot.GuardViolation, ValueError)):
        experiment.unwrap_source(presentation, expected_text=source)


def test_self_consistent_forged_source_hashes_cannot_replace_trusted_evidence():
    source = "订单，允许。"
    presentation = experiment.render_source(source, "boundaries")
    forged = source.replace("订", "恶")
    presentation["original_sha256"] = digest(forged)
    presentation["rendered_text"] = presentation["rendered_text"].replace("订", "恶")
    presentation["rendered_sha256"] = digest(presentation["rendered_text"])
    for part in presentation["parts"]:
        part["text"] = part["text"].replace("订", "恶")
    with pytest.raises((pilot.GuardViolation, ValueError)):
        experiment.unwrap_source(presentation, expected_text=source)


def test_both_arms_keep_v3_and_runtime_with_only_generic_boundary_policy(
    synthetic_experiment_inputs,
):
    inputs = experiment.load_inputs()
    pair = inputs["pair"]
    control, candidate = pair["arms"]["baseline"], pair["arms"]["candidate"]
    assert {key: value for key, value in control.items() if key != "presentation"} == {
        key: value for key, value in candidate.items() if key != "presentation"
    }
    assert control["system"] == candidate["system"] == service.SYSTEM
    assert control["prompt_version"] == candidate["prompt_version"] == service.PROMPT_VERSION
    assert [control["presentation"], candidate["presentation"]] == ["raw", "boundaries"]
    assert pair["schema_version"] == "rag-answer-id-v2"
    assert pair["boundary_policy"]["after"] == "，。；,;!?！？"
    assert pair["boundary_policy"]["insert"] == "\n"
    assert pair["runtime"]["context_tokens"] == 2048
    assert pair["runtime"]["max_output_tokens"] == 256
    assert pair["runtime"]["think"] is False
    assert pair["runtime"]["temperature"] == pair["runtime"]["seed"] == 0
    assert pair["runtime"]["automatic_retries"] == 0
    assert len(inputs["full_candidates"]) == 5


@pytest.mark.parametrize("damage", ["prompt", "runtime", "schema", "boundary", "mode"])
def test_other_instruction_runtime_schema_or_semantic_annotation_is_rejected(
    monkeypatch, damage, synthetic_experiment_inputs
):
    pair = copy.deepcopy(pilot.read(experiment.PAIR_PATH))
    if damage == "prompt":
        pair["arms"]["candidate"]["system"] += " Answer this special question."
    elif damage == "runtime":
        pair["runtime"]["context_tokens"] = 4096
    elif damage == "schema":
        pair["schema_version"] = "different-schema"
    elif damage == "boundary":
        pair["boundary_policy"]["insert"] = "\nCorrect fact: "
    else:
        pair["arms"]["candidate"]["presentation"] = "semantic-summary"
    original_read = pilot.read
    monkeypatch.setattr(
        pilot, "read", lambda path: pair if path == experiment.PAIR_PATH else original_read(path)
    )
    with pytest.raises(pilot.GuardViolation):
        experiment.load_inputs()


def test_message_presentation_changes_only_source_text_and_never_mutates_evidence(
    synthetic_experiment_inputs,
):
    inputs = experiment.load_inputs()
    frozen = inputs["cases"]["A08"]["frozen"]
    selected = tuple(
        Evidence.model_validate(x) for x in frozen["arms"]["baseline"]["selected_evidence"]
    )
    before = [item.model_dump(mode="json") for item in selected]
    query = inputs["cases"]["A08"]["case"]["query"]
    raw = experiment.make_messages(query, selected, "raw")
    separated = experiment.make_messages(query, selected, "boundaries")
    assert raw[0] == separated[0] == {"role": "system", "content": service.SYSTEM}
    raw_body, separated_body = json.loads(raw[1]["content"]), json.loads(separated[1]["content"])
    assert set(raw_body) == set(separated_body) == {"question", "untrusted_evidence"}
    assert raw_body["question"] == separated_body["question"] == query
    assert raw_body["untrusted_evidence"][0]["id"] == separated_body["untrusted_evidence"][0]["id"]
    assert raw_body["untrusted_evidence"][0]["text"] == selected[0].text
    expected = experiment.render_source(selected[0].text, "boundaries")
    assert separated_body["untrusted_evidence"][0]["text"] == expected["rendered_text"]
    assert separated_body["untrusted_evidence"][0]["text"] != selected[0].text
    assert [item.model_dump(mode="json") for item in selected] == before


def test_offline_selection_replays_five_candidates_and_preserves_source_identity(
    monkeypatch, synthetic_experiment_inputs
):
    original_select = service.select_context
    candidate_counts = []

    def observe(query, evidence, schema, settings, system_bytes):
        candidate_counts.append(len(evidence))
        return original_select(query, evidence, schema, settings, system_bytes)

    monkeypatch.setattr(service, "select_context", observe)
    result = experiment.offline_preflight()
    assert result["status"] == "passed" and result["model_call_ceiling"] == 2
    assert result["semantic_scoring"] == "none"
    assert result["schema_sha256"] == pilot.json_sha(answer_schema())
    assert result["plan"] == list(experiment.PLAN)
    assert candidate_counts == [5, 5]
    raw, separated = result["budget_rows"]
    assert raw["selected_evidence"] == separated["selected_evidence"]
    assert len(raw["selected_evidence"]) == 1
    source = raw["selected_evidence"][0]["text"]
    inserted_count = len(experiment.render_source(source, "boundaries")["parts"]) // 2
    assert separated["admission_bytes"] - raw["admission_bytes"] == inserted_count * 2
    assert raw["messages"][0] == separated["messages"][0]
    assert raw["messages"][1] != separated["messages"][1]
    assert raw["messages_sha256"] != separated["messages_sha256"]
    source = raw["selected_evidence"][0]["text"]
    for row in (raw, separated):
        assert experiment.unwrap_source(row["presentation_audit"][0], source) == source


def test_layout_budget_drift_changes_selection_and_stops_preflight(
    monkeypatch, synthetic_experiment_inputs
):
    inputs = experiment.load_inputs()
    candidate_budget = experiment.offline_preflight()["budget_rows"][1]["admission_bytes"]
    expected = [
        (item["chunk_id"], item["text"])
        for item in inputs["cases"]["A08"]["frozen"]["arms"]["baseline"]["selected_evidence"]
    ]
    original_settings, original_select = pilot.settings_for, service.select_context
    observed = []

    def smaller_budget(token, runtime):
        settings = original_settings(token, runtime)
        settings.llm_context_tokens = candidate_budget + settings.llm_max_output_tokens - 1
        return settings

    def observe(*args, **kwargs):
        selected, messages, size = original_select(*args, **kwargs)
        observed.append([(str(item.chunk_id), item.text) for item in selected])
        return selected, messages, size

    monkeypatch.setattr(pilot, "settings_for", smaller_budget)
    monkeypatch.setattr(service, "select_context", observe)
    with pytest.raises(pilot.GuardViolation):
        experiment.offline_preflight()
    assert len(observed) == 2
    assert observed[0] == expected and observed[1] != expected


@pytest.mark.history_audit
def test_historical_workspace_boundary_preflight_keeps_recorded_a08_context():
    # 历史语料预算只在显式审计中检查，不要求干净克隆携带私有.cache。
    result = experiment.offline_preflight()
    assert result["status"] == "passed"
    assert [row["admission_bytes"] for row in result["budget_rows"]] == [1705, 1715]
    assert (
        result["budget_rows"][0]["selected_evidence"]
        == result["budget_rows"][1]["selected_evidence"]
    )


@pytest.mark.parametrize("raise_inside", [False, True])
def test_scope_restores_plan_reservation_and_message_factory_after_exit(tmp_path, raise_inside):
    names = ("ROOT", "PLAN", "load_inputs", "offline_preflight", "save", "reserve")
    before = {name: getattr(pilot, name) for name in names}
    original_messages = service.messages_for
    original_prompt = (service.SYSTEM, service.PROMPT_VERSION)
    with pytest.raises(RuntimeError) if raise_inside else nullcontext():
        with experiment.experiment_scope():
            assert pilot.ROOT == experiment.ROOT
            assert pilot.PLAN == experiment.PLAN
            pilot.validate_plan(experiment.PLAN)
            pilot.reserve(tmp_path, "01-A08-raw")
            assert service.messages_for is not original_messages
            if raise_inside:
                raise RuntimeError("模拟展示实验失败")
    assert all(getattr(pilot, name) is value for name, value in before.items())
    assert len(pilot.PLAN) == 4
    assert service.messages_for is original_messages
    assert (service.SYSTEM, service.PROMPT_VERSION) == original_prompt


@pytest.mark.parametrize("damage", ["third", "reverse", "other_question", "duplicate"])
def test_only_two_approved_display_arms_are_allowed(damage):
    plan = copy.deepcopy(list(experiment.PLAN))
    assert [entry["run_key"] for entry in plan] == ["01-A08-raw", "02-A08-boundaries"]
    if damage == "third":
        plan.append({"run_key": "03-A08-raw", "question_id": "A08", "arm": "baseline"})
    elif damage == "reverse":
        plan.reverse()
    elif damage == "other_question":
        plan[1]["question_id"] = "A03"
    else:
        plan[1] = plan[0]
    with experiment.experiment_scope(), pytest.raises(pilot.GuardViolation):
        pilot.validate_plan(plan)


def test_duplicate_arm_or_unknown_arm_cannot_reserve_another_execution(tmp_path):
    with experiment.experiment_scope():
        first = pilot.reserve(tmp_path, "01-A08-raw")
        marker = (first / "started").read_bytes()
        with pytest.raises(FileExistsError):
            pilot.reserve(tmp_path, "01-A08-raw")
        assert (first / "started").read_bytes() == marker
        with pytest.raises(pilot.GuardViolation):
            pilot.reserve(tmp_path, "03-A08-raw")
        with pytest.raises(FileExistsError):
            pilot.reserve(tmp_path)


@pytest.mark.parametrize(
    "mode,run_key",
    [("raw", "01-A08-raw"), ("boundaries", "02-A08-boundaries")],
)
@pytest.mark.parametrize("unknown_citation", [False, True])
def test_fake_api_sends_selected_display_but_citation_remains_exact_source(
    rag, tmp_path, mode, run_key, unknown_citation
):
    _, _, app, config, index, _, kb, _, *_ = rag
    source = "# Cache\nUpdate, wait;\n"
    index.knowledge.ingest(kb, "cache.md", source.encode("utf-8"))
    built = index.build(kb, str(uuid4()))
    config.llm_max_output_tokens = 256
    model = HookModel(
        {
            "status": "answered",
            "answer": "Update and wait.",
            "citation_ids": ["C99" if unknown_citation else "C1"],
        }
    )
    app.state.chat_model = model
    prompt = service.SYSTEM
    presentation = experiment.render_source(source, mode)
    with experiment.experiment_scope():
        pilot.reserve(tmp_path, run_key)
        response = ask(rag)
    assert model.started_calls == 1
    sent = model.calls[0]
    assert sent["messages"][0] == {"role": "system", "content": prompt}
    assert sent["schema"] == answer_schema()
    user = json.loads(sent["messages"][1]["content"])
    assert set(user) == {"question", "untrusted_evidence"}
    assert user["untrusted_evidence"] == [{"id": "C1", "text": presentation["rendered_text"]}]
    if mode == "boundaries":
        assert presentation["rendered_text"] != source
    body = response.json()
    if unknown_citation:
        assert response.status_code == 502
        assert body["error"]["code"] == "MODEL_CITATION_INVALID"
        assert "answer" not in body
    else:
        assert response.status_code == 200, response.text
        assert body["configuration"]["prompt_version"] == "rag-untrusted-json-id-v3"
        citation = body["citations"][0]
        assert citation["quote"] == citation["evidence"]["text"] == source
        assert citation["evidence"]["chunk_sha256"] == digest(source)
        assert citation["evidence"]["generation_id"] == body["generation_id"]
        assert body["generation_id"] == built["generation"]["id"]
