"""只读校验存档字节；工程源文件漂移与原始响应完整性分别报告。"""

import base64
import hashlib
import json
import re
from pathlib import Path


def _owned_path(root: Path, relative: str) -> Path:
    candidate = (root / relative).resolve()
    assert candidate.is_relative_to(root.resolve()), "历史审计路径越出当前项目"
    return candidate


def artifact_bytes(root: Path, relative: str, expected: str) -> bytes:
    assert relative.startswith(".cache/test-results/"), "原件审计只能读取测试存档"
    assert re.fullmatch(r"[0-9a-f]{64}", expected), "存档参考哈希格式无效"
    path = _owned_path(root, relative)
    assert path.is_relative_to((root / ".cache/test-results").resolve()), "存档路径越出测试目录"
    assert path.is_file(), f"历史存档缺失，请恢复授权原件后再审计：{relative}"
    data = path.read_bytes()
    assert hashlib.sha256(data).hexdigest() == expected, f"历史存档内容哈希不一致：{relative}"
    return data


def verified_json(root: Path, relative: str, expected: str):
    return json.loads(artifact_bytes(root, relative, expected).decode("utf-8-sig"))


def audit_artifacts(root: Path, files: dict[str, str]) -> int:
    assert files, "历史存档清单不能为空"
    for relative, expected in files.items():
        artifact_bytes(root, relative, expected)
    return len(files)


def audit_provider_bytes(record: dict) -> int:
    observations = record.get("provider", [])
    assert observations, "存档缺少原始供应商响应记录"
    for observation in observations:
        raw = base64.b64decode(observation["raw_base64"], validate=True)
        assert hashlib.sha256(raw).hexdigest() == observation["observed_bytes_sha256"], (
            "存档原始响应字节与观测哈希不一致"
        )
        assert len(raw) == observation["observed_byte_count"], "存档响应字节长度不一致"
    return len(observations)


def workspace_drift(root: Path, files: dict[str, str]) -> list[str]:
    """当前代码可以演进；返回工作区差异，不将它误判成存档响应篡改。"""
    changed = []
    for relative, expected in files.items():
        assert not relative.startswith(".cache/"), "工作区对照不能混入存档原件"
        path = _owned_path(root, relative)
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            changed.append(relative)
    return changed


def workspace_reference_drift(root: Path, references: dict[str, dict[str, str]]) -> dict:
    """合并多份工作区参考但保留来源和冲突，不将合法工程演进当作原件破坏。"""
    grouped = {}
    for origin, files in references.items():
        for relative, expected in files.items():
            assert not relative.startswith(".cache/"), "工作区对照不能混入存档原件"
            grouped.setdefault(relative, []).append({"origin": origin, "sha256": expected})
    changed, conflicts = [], []
    for relative, expected in sorted(grouped.items()):
        path = _owned_path(root, relative)
        actual = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        row = {"path": relative, "actual_sha256": actual, "references": expected}
        if len({item["sha256"] for item in expected}) > 1:
            conflicts.append(row)
        if any(item["sha256"] != actual for item in expected):
            changed.append(row)
    return {
        "coverage": list(references),
        "reference_count": sum(map(len, references.values())),
        "unique_path_count": len(grouped),
        "changed": changed,
        "reference_conflicts": conflicts,
    }
