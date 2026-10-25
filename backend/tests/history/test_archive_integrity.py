"""显式历史审计；缺原件即失败，不调用旧执行器、数据库或真实模型。"""

import json
from pathlib import Path

import pytest
from archive_checks import (
    audit_artifacts,
    audit_provider_bytes,
    verified_json,
    workspace_reference_drift,
)

ROOT = Path(__file__).resolve().parents[3]
B05_MANIFEST_SHA256 = "dd91e1e12883bcaa8a1119921759bb3d6b4c6128a91b9ca8b0d00972446cdc9b"
R2F_MANIFEST_SHA256 = "30945657064bf52198b9c3fcd5546d8da906c4220159fa9c37531fe97f9ec5ff"


@pytest.mark.history_audit
def test_original_twenty_responses_match_accepted_manifest_and_raw_bytes():
    manifest = verified_json(
        ROOT, ".cache/test-results/b05-c/delivery-manifest.json", B05_MANIFEST_SHA256
    )
    assert len(manifest["cases"]) == 20
    assert len({case["question_id"] for case in manifest["cases"]}) == 20
    for case in manifest["cases"]:
        record = verified_json(
            ROOT, f".cache/test-results/b05-c/cases/{case['question_id']}.json", case["sha256"]
        )
        assert record["question_id"] == case["question_id"]
        audit_provider_bytes(record)


@pytest.mark.history_audit
def test_r2f_and_preceding_archives_match_frozen_hashes_independently_of_current_code(
    record_testsuite_property,
):
    manifest = verified_json(
        ROOT, ".cache/test-results/r2-f/delivery-manifest.json", R2F_MANIFEST_SHA256
    )
    audit_artifacts(ROOT, manifest["files"])
    history_path = ".cache/test-results/r2-f/history-before.json"
    history = verified_json(ROOT, history_path, manifest["files"][history_path])
    artifacts = {
        entry["path"]: entry["sha256"]
        for entry in history["files"]
        if entry["path"].startswith(".cache/test-results/")
    }
    workspace = {
        entry["path"]: entry["sha256"]
        for entry in history["files"]
        if not entry["path"].startswith(".cache/")
    }
    audit_artifacts(ROOT, artifacts)
    frozen_path = ".cache/test-results/r2-f/frozen-inputs.json"
    frozen = verified_json(ROOT, frozen_path, manifest["files"][frozen_path])
    frozen_workspace = {
        path: expected
        for path, expected in frozen["input_hashes"].items()
        if not path.startswith(".cache/")
    }
    # 单独保留工程演进诊断，禁止用旧脚本哈希漂移声称原始模型响应被篡改。
    record_testsuite_property(
        "workspace_source_drift_not_response_tampering",
        json.dumps(
            workspace_reference_drift(
                ROOT,
                {
                    "history-before": workspace,
                    "frozen-inputs": frozen_workspace,
                },
            ),
            ensure_ascii=False,
        ),
    )
