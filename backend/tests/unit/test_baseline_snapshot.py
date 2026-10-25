"""合成仓库验证候选目录、安全扫描与CI边界，不运行Git或容器。"""

import hashlib
import importlib.util
import json
import re
from pathlib import Path

import pytest
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[3]
_SPEC = importlib.util.spec_from_file_location(
    "engrag_baseline_snapshot_tests", PROJECT_ROOT / "scripts/baseline_snapshot.py"
)
assert _SPEC is not None and _SPEC.loader is not None
snapshot = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(snapshot)


@pytest.fixture
def repository(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    return repo


@pytest.mark.parametrize(
    "relative",
    [
        "../outside.txt",
        ".cache/result.json",
        "data/document.txt",
        "models/tokenizer.json",
        ".tools/tool.exe",
        "backend/.venv/python.exe",
        ".env",
        "backend/.env.local",
        "model.gguf",
        "model.safetensors",
        "metadata.sqlite",
        "metadata.sqlite3",
        "store.db",
        "credential.key",
        "credential.pem",
        "credential.p12",
        "credential.pfx",
        "model.onnx",
        "model.bin",
        "model.pt",
        "model.pth",
        "model.ckpt",
        "model.h5",
        "model.hdf5",
        "model.npz",
        "model.npy",
        "model.pkl",
        "model.joblib",
        "model.onnx.part",
        "model.ONNX.PART",
        "store.sqlite.bak",
        "credentials.pem.bak",
        "store.sqlite-wal",
        "store.sqlite-shm",
        "store.sqlite3-wal",
        "store.db-shm",
        "STORE.SQLITE-WAL",
        ".CACHE/result.json",
        "Models/weights.txt",
        "backend/DATA/document.txt",
        ".ENV",
        ".ENV.example",
        "backend/.Env.local",
    ],
)
def test_private_cache_runtime_weights_database_or_secret_paths_are_not_candidates(
    repository, relative
):
    with pytest.raises(ValueError):
        snapshot.validate_candidate(repository, relative)


def test_env_example_is_allowed_and_returns_original_file(repository):
    target = repository / ".env.example"
    target.write_bytes(b"PUBLIC_SETTING=example\n")
    assert snapshot.validate_candidate(repository, ".env.example") == target


@pytest.mark.parametrize("kind", ["file", "parent_directory"])
def test_candidate_cannot_follow_symlink_to_outside_repository(repository, tmp_path, kind):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "source.txt").write_bytes(b"outside synthetic data")
    link = repository / ("linked.txt" if kind == "file" else "linked-directory")
    try:
        link.symlink_to(
            outside / "source.txt" if kind == "file" else outside,
            target_is_directory=kind == "parent_directory",
        )
    except (OSError, NotImplementedError):
        pytest.skip("当前平台未授权创建测试符号链接；Linux默认回归必须实际执行此场景")
    relative = link.name if kind == "file" else f"{link.name}/source.txt"
    with pytest.raises(ValueError, match="符号链接或越界"):
        snapshot.validate_candidate(repository, relative)


@pytest.mark.parametrize("kind", ["file", "directory"])
def test_candidate_cannot_alias_internal_private_cache_through_symlink(repository, kind):
    private = repository / ".cache"
    private.mkdir()
    (private / "hidden.txt").write_text("synthetic private runtime data", encoding="utf-8")
    alias = repository / ("public-alias.txt" if kind == "file" else "public-directory")
    try:
        alias.symlink_to(
            private / "hidden.txt" if kind == "file" else private,
            target_is_directory=kind == "directory",
        )
    except (OSError, NotImplementedError):
        pytest.skip("当前平台未授权创建测试符号链接；Linux默认回归必须实际执行此场景")
    relative = alias.name if kind == "file" else f"{alias.name}/hidden.txt"
    with pytest.raises(ValueError, match="符号链接或越界"):
        snapshot.validate_candidate(repository, relative)


def test_candidate_rejects_junction_ancestor_without_creating_windows_junction(
    repository, monkeypatch
):
    # 合成Path元数据模拟junction，不调用Windows命令或调整宿主安全策略。
    alias = repository / "public-directory"
    alias.mkdir()
    (alias / "hidden.txt").write_text("synthetic data", encoding="utf-8")
    original = type(repository).is_junction
    monkeypatch.setattr(
        type(repository), "is_junction", lambda path: path == alias or original(path)
    )
    with pytest.raises(ValueError, match="目录联接"):
        snapshot.validate_candidate(repository, "public-directory/hidden.txt")


@pytest.mark.parametrize("data", [b"\xff\xfe", b"\x80", b"\xc0\xaf"])
def test_unknown_non_utf8_asset_fails_before_creating_snapshot(repository, monkeypatch, data):
    source = repository / "unknown.asset"
    source.write_bytes(data)
    monkeypatch.setattr(snapshot, "candidate_paths", lambda *args: [source.name])
    destination = repository / ".cache/baseline-validation/batch/source"
    with pytest.raises(ValueError, match="未知二进制"):
        snapshot.create_snapshot(repository, destination, "synthetic-git")
    assert source.read_bytes() == data
    assert not destination.exists()
    assert not (destination.parent / "source-manifest.json").exists()


@pytest.mark.parametrize("codepoint", [0, 1, 11, 12, 27, 31])
def test_decodable_binary_control_characters_are_rejected_before_splitting_lines(
    repository, monkeypatch, codepoint
):
    source = repository / "unknown.asset"
    data = ("public text" + chr(codepoint) + "synthetic payload\n").encode("utf-8")
    source.write_bytes(data)
    monkeypatch.setattr(snapshot, "candidate_paths", lambda *args: [source.name])
    destination = repository / ".cache/baseline-validation/batch/source"
    with pytest.raises(ValueError, match="二进制控制字符"):
        snapshot.create_snapshot(repository, destination, "synthetic-git")
    assert source.read_bytes() == data
    assert not destination.exists()
    assert not (destination.parent / "source-manifest.json").exists()


def test_ordinary_utf8_text_with_tab_crlf_remains_allowed(repository, monkeypatch):
    source = repository / "public.txt"
    data = "公开说明\t保留原文\r\n下一行\n".encode()
    source.write_bytes(data)
    monkeypatch.setattr(snapshot, "candidate_paths", lambda *args: [source.name])
    destination = repository / ".cache/baseline-validation/batch/source"
    report = snapshot.create_snapshot(repository, destination, "synthetic-git")
    assert report["file_count"] == 1
    assert (destination / source.name).read_bytes() == data


def test_snapshot_copies_only_candidates_preserves_bytes_and_does_not_touch_git_index(
    repository, monkeypatch
):
    source = repository / "backend" / "example.py"
    source.parent.mkdir()
    original = b'# synthetic\r\nprint("public")\n'
    source.write_bytes(original)
    (repository / "README.md").write_bytes(b"# Synthetic baseline\n")
    (repository / ".env.example").write_bytes(b"PUBLIC_SETTING=example\n")
    omitted = repository / "not-a-candidate.txt"
    omitted.write_bytes(b"not included")
    git_index = repository / ".git" / "index"
    git_index.parent.mkdir()
    git_index.write_bytes(b"synthetic index state")
    index_before = git_index.read_bytes()
    calls = []

    def candidates(repo, git_exe):
        calls.append((repo, git_exe))
        return ["backend/example.py", "README.md", ".env.example"]

    def forbidden_process(*args, **kwargs):
        pytest.fail("合成快照测试不得运行Git或其他子进程")

    monkeypatch.setattr(snapshot, "candidate_paths", candidates)
    monkeypatch.setattr(snapshot.subprocess, "run", forbidden_process)
    destination = repository / ".cache/baseline-validation/batch/source"
    result = snapshot.create_snapshot(repository, destination, "synthetic-git-not-executed")
    assert calls == [(repository.resolve(), "synthetic-git-not-executed")]
    assert result["file_count"] == 3 and result["markdown_count"] == 1
    assert result["git_index_modified"] is False and result["history_cache_copied"] is False
    assert (destination / "backend/example.py").read_bytes() == source.read_bytes() == original
    assert not (destination / omitted.name).exists()
    assert not (destination / ".git").exists()
    manifest = json.loads((destination.parent / "source-manifest.json").read_text(encoding="utf-8"))
    assert manifest == result
    copied = next(row for row in manifest["files"] if row["path"] == "backend/example.py")
    assert copied["sha256"] == hashlib.sha256(original).hexdigest()
    assert copied["bytes"] == len(original)
    assert git_index.read_bytes() == index_before


@pytest.mark.parametrize("relative", ["outside", "../outside", ".cache/other-directory"])
def test_snapshot_destination_cannot_escape_reserved_project_directory(
    repository, monkeypatch, relative
):
    monkeypatch.setattr(snapshot, "candidate_paths", lambda *args: [])
    with pytest.raises(ValueError, match="验证目录必须"):
        snapshot.create_snapshot(repository, repository / relative, "synthetic-git")


def test_existing_destination_is_rejected_without_overwriting_or_cleaning(repository, monkeypatch):
    destination = repository / ".cache/baseline-validation/batch/source"
    destination.mkdir(parents=True)
    original = destination / "existing.txt"
    original.write_bytes(b"keep existing data")
    monkeypatch.setattr(snapshot, "candidate_paths", lambda *args: [])
    with pytest.raises(FileExistsError, match="不覆盖或清理"):
        snapshot.create_snapshot(repository, destination, "synthetic-git")
    assert original.read_bytes() == b"keep existing data"


@pytest.mark.parametrize("kind", ["provider_token", "private_key_header", "aws_access_key"])
def test_high_risk_secret_stops_snapshot_without_disclosing_match(
    repository, monkeypatch, capsys, kind
):
    values = {
        "provider_token": "ghp_" + "a" * 32,
        "private_key_header": "-----BEGIN " + "PRIVATE KEY-----",
        "aws_access_key": "AKIA" + "A" * 16,
    }
    secret = values[kind]
    source = repository / "candidate.txt"
    source.write_text("public first line\n" + secret + "\n", encoding="utf-8")
    monkeypatch.setattr(snapshot, "candidate_paths", lambda *args: [source.name])
    destination = repository / ".cache/baseline-validation/batch/source"
    with pytest.raises(ValueError) as rejected:
        snapshot.create_snapshot(repository, destination, "synthetic-git")
    captured = capsys.readouterr()
    output = str(rejected.value) + captured.out + captured.err
    assert secret not in output
    assert kind in output and "candidate.txt" in output and "2" in output
    assert not destination.exists()
    assert source.read_text(encoding="utf-8").splitlines()[1] == secret


def test_review_findings_contain_only_path_line_and_category(repository, monkeypatch, capsys):
    source = repository / "candidate.py"
    secret = "synthetic-review-value"
    source.write_text("api_key = '" + secret + "'\n", encoding="utf-8")
    monkeypatch.setattr(snapshot, "candidate_paths", lambda *args: [source.name])
    destination = repository / ".cache/baseline-validation/batch/source"
    report = snapshot.create_snapshot(repository, destination, "synthetic-git")
    assert report["sensitive_findings"] == [
        {
            "path": source.name,
            "line": 1,
            "category": "literal_secret_review",
        }
    ]
    captured = capsys.readouterr()
    serialized = json.dumps(report) + captured.out + captured.err
    assert secret not in serialized
    assert set(report["sensitive_findings"][0]) == {"path", "line", "category"}


def test_default_ci_is_read_only_pinned_and_runs_locked_offline_without_live_services():
    workflow = yaml.safe_load(
        (PROJECT_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    )
    assert workflow["permissions"] == {"contents": "read"}
    job = workflow["jobs"]["offline"]
    assert "services" not in job
    assert re.fullmatch(r".+@sha256:[0-9a-f]{64}", job["container"]["image"])
    assert job["env"]["UV_PYTHON_DOWNLOADS"] == "never"
    for step in job["steps"]:
        if "uses" in step:
            assert re.fullmatch(r"[^@]+@[0-9a-f]{40}", step["uses"])
    checkout = next(
        step for step in job["steps"] if step.get("uses", "").startswith("actions/checkout@")
    )
    assert checkout["with"]["persist-credentials"] is False
    install = next(step["run"] for step in job["steps"] if " sync " in step.get("run", ""))
    tests = next(step["run"] for step in job["steps"] if "pytest" in step.get("run", ""))
    assert "--locked" in install
    assert all(flag in tests for flag in ("--locked", "--offline", "--no-sync"))
    assert not any(
        flag in tests
        for flag in ("--run-llm", "--run-embedding", "--run-qdrant", "--run-history-audits")
    )
