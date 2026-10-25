"""两个真实 Uvicorn 进程使用同一 SQLite 与原文目录，验证服务重启恢复。"""

import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx


def test_metadata_source_and_chunks_survive_real_process_restart(tmp_path: Path) -> None:
    token = secrets.token_urlsafe(32)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    environment = {
        **os.environ,
        "ENGRAG_ACCESS_TOKEN": token,
        "ENGRAG_DATA_DIR": str(tmp_path / "persistent-store"),
    }
    log_path = tmp_path / "server.log"
    source = "# restart\r\n真实进程与SQLite\n```java\nclass A {}\n```\n".encode()
    report = {"status": "running", "kind": "real_uvicorn_process_restart_sqlite_and_files"}
    report_path = (
        Path(__file__).resolve().parents[3] / ".cache/test-results/b02-process-restart.json"
    )
    headers = {"Authorization": f"Bearer {token}"}
    base = f"http://127.0.0.1:{port}"

    def stop(process):
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)

    def start():
        stream = log_path.open("ab")
        try:
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "engrag.main:create_app",
                    "--factory",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                    "--workers",
                    "1",
                    "--no-access-log",
                ],
                env=environment,
                stdout=stream,
                stderr=subprocess.STDOUT,
            )
        finally:
            stream.close()
        # Windows绑定目录冷导入曾实测18.65秒；就绪验证不承担15秒启动性能指标。
        started = time.monotonic()
        deadline = started + 60
        with httpx.Client(trust_env=False, timeout=0.5) as client:
            while time.monotonic() < deadline and process.poll() is None:
                try:
                    if client.get(base + "/health/live").status_code == 200:
                        report.setdefault("startup_seconds", []).append(time.monotonic() - started)
                        return process
                except httpx.RequestError:
                    pass
                time.sleep(0.05)
        stop(process)
        raise AssertionError("验证服务未启动：" + log_path.read_text(encoding="utf-8"))

    try:
        first = start()
        try:
            report["first_pid"] = first.pid
            with httpx.Client(
                base_url=base, headers=headers, trust_env=False, timeout=10
            ) as client:
                kb_response = client.post("/api/v1/knowledge-bases", json={"name": "重启验证"})
                kb_response.raise_for_status()
                kb = kb_response.json()["id"]
                response = client.post(
                    f"/api/v1/knowledge-bases/{kb}/documents",
                    params={"filename": "restart.md"},
                    content=source,
                )
                response.raise_for_status()
                imported = response.json()
                revision, chunk_set = imported["revision"]["id"], imported["chunk_set"]["id"]
                chunks_path = (
                    f"/api/v1/knowledge-bases/{kb}/revisions/{revision}"
                    f"/chunk-sets/{chunk_set}/chunks"
                )
                before_chunks = client.get(chunks_path).json()
                assert (
                    client.get(f"/api/v1/knowledge-bases/{kb}/revisions/{revision}/source").content
                    == source
                )
        finally:
            stop(first)
        second = start()
        try:
            report["second_pid"] = second.pid
            assert second.pid != first.pid
            with httpx.Client(
                base_url=base, headers=headers, trust_env=False, timeout=10
            ) as client:
                restored = client.get(f"/api/v1/knowledge-bases/{kb}/revisions/{revision}")
                restored.raise_for_status()
                assert restored.json() == imported["revision"]
                assert client.get(chunks_path).json() == before_chunks
                assert (
                    client.get(f"/api/v1/knowledge-bases/{kb}/revisions/{revision}/source").content
                    == source
                )
                repeated = client.post(
                    f"/api/v1/knowledge-bases/{kb}/documents",
                    params={"filename": "restart.md"},
                    content=source,
                )
                assert repeated.status_code == 200
                assert repeated.json()["revision"]["id"] == revision
            report.update(
                {
                    "status": "passed",
                    "revision_id": revision,
                    "chunk_set_id": chunk_set,
                    "source_sha256": hashlib.sha256(source).hexdigest(),
                    "source_bytes": len(source),
                    "chunk_count": before_chunks["total"],
                    "metadata_equal": True,
                    "source_equal": True,
                    "chunks_equal": True,
                    "repeat_reused": True,
                }
            )
        finally:
            stop(second)
    except BaseException as error:
        report.update({"status": "failed", "error_type": type(error).__name__})
        raise
    finally:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    assert token not in log_path.read_text(encoding="utf-8")
