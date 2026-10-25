"""用临时合成原件验证审计失败路径，不依赖本机历史.cache。"""

import base64
import hashlib
import json
import sys
from pathlib import Path

import pytest

# 这里只导入纯只读审计函数，不加载真实历史数据。
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "history"))
from archive_checks import (  # noqa: E402
    artifact_bytes,
    audit_artifacts,
    audit_provider_bytes,
    verified_json,
    workspace_drift,
    workspace_reference_drift,
)


def test_missing_explicit_archive_fails_instead_of_skipping(tmp_path):
    with pytest.raises(AssertionError, match="历史存档缺失"):
        artifact_bytes(tmp_path, ".cache/test-results/history/missing.json", "a" * 64)


def test_archive_hash_change_fails_even_when_json_remains_valid(tmp_path):
    relative = ".cache/test-results/history/result.json"
    target = tmp_path / relative
    target.parent.mkdir(parents=True)
    target.write_text('{"answer":"original"}', encoding="utf-8")
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    assert verified_json(tmp_path, relative, digest)["answer"] == "original"
    assert audit_artifacts(tmp_path, {relative: digest}) == 1
    target.write_text('{"answer":"changed"}', encoding="utf-8")
    with pytest.raises(AssertionError, match="历史存档内容哈希不一致"):
        artifact_bytes(tmp_path, relative, digest)


@pytest.mark.parametrize("relative", ["../outside.json", "/etc/passwd", "backend/source.py"])
def test_archive_only_audit_rejects_unrelated_paths(tmp_path, relative):
    with pytest.raises(AssertionError, match="只能读取测试存档"):
        artifact_bytes(tmp_path, relative, "a" * 64)


def test_archive_prefixed_traversal_is_still_rejected(tmp_path):
    with pytest.raises(AssertionError, match="越出当前项目"):
        artifact_bytes(tmp_path, ".cache/test-results/../../../outside.json", "a" * 64)


def test_partial_failed_response_is_audited_by_bytes_without_claiming_success():
    raw = b'{"message":'
    record = {
        "provider": [
            {
                "raw_base64": base64.b64encode(raw).decode(),
                "observed_byte_count": len(raw),
                "observed_bytes_sha256": hashlib.sha256(raw).hexdigest(),
                "stream_complete": False,
            }
        ]
    }
    assert audit_provider_bytes(record) == 1
    record["provider"][0]["raw_base64"] = base64.b64encode(b"changed").decode()
    with pytest.raises(AssertionError, match="原始响应字节"):
        audit_provider_bytes(record)


def test_workspace_evolution_is_reported_separately_from_unchanged_archive(tmp_path):
    relative = ".cache/test-results/history/result.json"
    artifact = tmp_path / relative
    artifact.parent.mkdir(parents=True)
    artifact.write_text(json.dumps({"answer": "unchanged"}), encoding="utf-8")
    archive_hash = hashlib.sha256(artifact.read_bytes()).hexdigest()
    source = tmp_path / "script.py"
    source.write_text("old", encoding="utf-8")
    old_source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    source.write_text("new", encoding="utf-8")
    assert audit_artifacts(tmp_path, {relative: archive_hash}) == 1
    assert workspace_drift(tmp_path, {"script.py": old_source_hash}) == ["script.py"]


def test_workspace_diagnostics_cover_frozen_references_and_preserve_conflicting_hashes(tmp_path):
    source = tmp_path / "script.py"
    source.write_text("current", encoding="utf-8")
    current = hashlib.sha256(source.read_bytes()).hexdigest()
    earlier = hashlib.sha256(b"earlier").hexdigest()
    report = workspace_reference_drift(
        tmp_path,
        {
            "history-before": {"script.py": current},
            "frozen-inputs": {"script.py": earlier, "missing-script.py": "a" * 64},
        },
    )
    assert report["coverage"] == ["history-before", "frozen-inputs"]
    assert report["reference_count"] == 3 and report["unique_path_count"] == 2
    assert {row["path"] for row in report["changed"]} == {"script.py", "missing-script.py"}
    assert len(report["reference_conflicts"]) == 1
    conflict = report["reference_conflicts"][0]
    assert conflict["path"] == "script.py" and conflict["actual_sha256"] == current
    assert conflict["references"] == [
        {"origin": "history-before", "sha256": current},
        {"origin": "frozen-inputs", "sha256": earlier},
    ]
