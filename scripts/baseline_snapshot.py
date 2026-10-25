"""按Git候选清单建立干净验证目录；不暂存，不复制运行缓存或凭据。"""

import argparse
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

DENIED_PARTS = {".git", ".cache", ".tools", ".venv", "__pycache__", "data", "models"}
DENIED_SUFFIXES = {
    ".db",
    ".sqlite",
    ".sqlite3",
    ".log",
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".gguf",
    ".safetensors",
    ".onnx",
    ".bin",
    ".pt",
    ".pth",
    ".ckpt",
    ".h5",
    ".hdf5",
    ".npz",
    ".npy",
    ".pkl",
    ".joblib",
}
SECRET_PATTERNS = {
    "private_key_header": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "provider_token": r"(?:ghp_|github_pat_|sk-proj-)[A-Za-z0-9_-]{20,}",
    "aws_access_key": r"AKIA[A-Z0-9]{16}",
    "credential_url_review": r"https?://[^/\s:@]+:[^/\s@]+@",
    "literal_secret_review": r"(?i)(?:access_token|api_key|password|secret)\s*[:=]\s*['\"][^'\"\r\n]{12,}['\"]",
}


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate_candidate(repo: Path, relative: str) -> Path:
    item = Path(relative)
    if (
        item.is_absolute()
        or ".." in item.parts
        or DENIED_PARTS.intersection(part.casefold() for part in item.parts)
    ):
        raise ValueError(f"候选路径不在公开清单范围：{relative}")
    if item.name.casefold().startswith(".env") and item.name != ".env.example":
        raise ValueError(f"禁止复制真实环境配置：{relative}")
    if DENIED_SUFFIXES.intersection(suffix.casefold() for suffix in item.suffixes) or re.search(
        r"\.(?:db|sqlite3?)(?:[.\-].*)?$", item.name.casefold()
    ):
        raise ValueError(f"禁止复制运行数据或密钥/权重：{relative}")
    source = repo / item
    for ancestor in (source, *source.parents):
        if ancestor == repo:
            break
        if ancestor.is_symlink() or ancestor.is_junction():
            raise ValueError(f"候选符号链接或越界路径（含目录联接）不允许复制：{relative}")
    if source.is_symlink() or not source.resolve(strict=True).is_relative_to(repo):
        raise ValueError(f"候选符号链接或越界路径：{relative}")
    if not source.is_file():
        raise ValueError(f"候选不是普通文件：{relative}")
    return source


def candidate_paths(repo: Path, git_exe: str) -> list[str]:
    result = subprocess.run(
        [git_exe, "-C", str(repo), "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        check=True,
        capture_output=True,
    )
    return sorted(set(x.decode("utf-8") for x in result.stdout.split(b"\0") if x))


def create_snapshot(repo: Path, destination: Path, git_exe: str) -> dict:
    repo = repo.resolve(strict=True)
    destination = destination.resolve()
    permitted = (repo / ".cache" / "baseline-validation").resolve()
    if not permitted.is_relative_to(repo) or not destination.is_relative_to(permitted):
        raise ValueError("验证目录必须位于本项目.cache/baseline-validation内")
    if destination.exists():
        raise FileExistsError("验证目录已存在，不覆盖或清理既有文件")
    candidates = candidate_paths(repo, git_exe)
    sources = [(name, validate_candidate(repo, name)) for name in candidates]
    findings = []
    for name, source in sources:
        try:
            text = source.read_text(encoding="utf-8-sig")
        except UnicodeError:
            raise ValueError(f"未知二进制须人工确认公开资产后才能导出：{name}") from None
        if any(ord(char) < 32 and char not in "\t\r\n" for char in text):
            raise ValueError(f"包含二进制控制字符的候选须人工确认：{name}")
        for number, line in enumerate(text.splitlines(), 1):
            for category, pattern in SECRET_PATTERNS.items():
                if re.search(pattern, line):
                    # 审查记录只保留位置和类别，不复制匹配的疑似秘密值。
                    findings.append({"path": name, "line": number, "category": category})
    if any(
        x["category"] in {"private_key_header", "provider_token", "aws_access_key"}
        for x in findings
    ):
        raise ValueError(f"发现高风险凭据格式，拒绝建立副本：{findings}")
    destination.mkdir(parents=True, exist_ok=False)
    manifest = []
    for name, source in sources:
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        fingerprint = digest(source)
        if digest(target) != fingerprint:
            raise ValueError(f"复制后文件哈希不一致：{name}")
        manifest.append({"path": name, "sha256": fingerprint, "bytes": source.stat().st_size})
    report = {
        "status": "snapshot_created",
        "source": str(repo),
        "destination": str(destination),
        "file_count": len(manifest),
        "markdown_count": sum(x["path"].endswith(".md") for x in manifest),
        "files": manifest,
        "sensitive_findings": findings,
        "history_cache_copied": False,
        "git_index_modified": False,
    }
    with (destination.parent / "source-manifest.json").open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--git-exe", default=shutil.which("git"))
    args = parser.parse_args()
    if not args.git_exe:
        parser.error("找不到Git，请通过--git-exe指定已有工具；不会安装或初始化仓库")
    report = create_snapshot(args.repo, args.destination, args.git_exe)
    print(
        json.dumps(
            {
                key: report[key]
                for key in ("status", "file_count", "markdown_count", "sensitive_findings")
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
