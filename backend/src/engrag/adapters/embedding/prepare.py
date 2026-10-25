"""显式联网准备公开固定模型；所有产物仅写入项目缓存。"""

import hashlib
import os
import shutil
import time
from uuid import uuid4

import httpx

from engrag.adapters.embedding.e5 import DEFAULT_MODEL_DIR, FILES, MODEL_ID, REVISION, verify_files


def main() -> None:
    directory = DEFAULT_MODEL_DIR
    for parent in [*reversed(directory.parents), directory]:
        if parent.is_symlink():
            raise RuntimeError("模型缓存路径不能包含符号链接")
    directory.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=30, follow_redirects=True, trust_env=False) as client:
        for name, (size, expected) in FILES.items():
            target = directory / name
            if target.exists():
                if target.is_symlink():
                    raise RuntimeError("拒绝模型文件链接")
                with target.open("rb") as source:
                    valid = (
                        target.stat().st_size == size
                        and hashlib.file_digest(source, "sha256").hexdigest() == expected
                    )
                if valid:
                    print(f"cached {name}", flush=True)
                    continue
                raise RuntimeError("已有模型文件损坏，保留原文件供人工核对")
            temporary = directory / f"{name}.{uuid4().hex}.part"
            started, count, last_report = time.monotonic(), 0, 0
            digest = hashlib.sha256()
            try:
                with (
                    temporary.open("xb") as output,
                    client.stream(
                        "GET", f"https://huggingface.co/{MODEL_ID}/resolve/{REVISION}/onnx/{name}"
                    ) as response,
                ):
                    response.raise_for_status()
                    for part in response.iter_bytes(1024 * 1024):
                        count += len(part)
                        if count > size or time.monotonic() - started > 900:
                            raise RuntimeError("下载大小或总时限超出预期")
                        output.write(part)
                        digest.update(part)
                        if count - last_report >= 32 * 1024 * 1024:
                            print(f"download {name}: {count}/{size} bytes", flush=True)
                            last_report = count
                    output.flush()
                    os.fsync(output.fileno())
                if count != size or digest.hexdigest() != expected:
                    raise RuntimeError("下载文件完整性校验失败")
                # 不覆盖任何已有目标；仅清理本操作创建的临时文件。
                # Windows Docker 绑定目录不假设支持硬链接；排他创建仍禁止覆盖。
                with temporary.open("rb") as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output, 1024 * 1024)
                    output.flush()
                    os.fsync(output.fileno())
            finally:
                temporary.unlink(missing_ok=True)
    verify_files(directory)
    print("model ready: fixed revision and SHA256 verified", flush=True)


if __name__ == "__main__":
    main()
