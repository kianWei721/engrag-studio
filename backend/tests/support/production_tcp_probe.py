"""B1正式Lifespan与回环TCP验收，不加载Embedding或调用LLM。"""

import json
import secrets
import socket
import sqlite3

import httpx
from production_server import production_server

from engrag.core.config import PROJECT_ROOT


def main() -> None:
    directory = PROJECT_ROOT / ".cache/test-results/b05-b/b1"
    directory.mkdir(parents=True, exist_ok=True)
    output = directory / "result.json"
    if output.exists():
        raise RuntimeError("已有B1结果，拒绝覆盖")
    token = secrets.token_urlsafe(32)
    store = directory / "store"
    log = directory / "uvicorn.log"
    report = {"status": "running", "kind": "production_factory_lifespan_real_tcp", "checks": []}
    try:
        with production_server(
            {
                "ENGRAG_ACCESS_TOKEN": token,
                "ENGRAG_DATA_DIR": str(store),
                "ENGRAG_QDRANT_URL": "http://qdrant:6333",
                "ENGRAG_EMBEDDING_ENABLED": "false",
                "ENGRAG_LLM_MODE": "disabled",
            },
            log,
        ) as (base, port, startup_ms):
            report["startup_ms"] = startup_ms
            with httpx.Client(base_url=base, trust_env=False, timeout=5) as client:
                for path in ("/health/live", "/health/ready"):
                    response = client.get(path)
                    assert response.status_code == 200
                    report["checks"].append(
                        {"path": path, "status": response.status_code, "body": response.json()}
                    )
                # 仅发送请求头，正文未到达仍必须立即401，证明先于正文解析拒绝。
                for mode in ("missing", "wrong"):
                    auth = (
                        ""
                        if mode == "missing"
                        else f"Authorization: Bearer {secrets.token_urlsafe(32)}\r\n"
                    )
                    with socket.create_connection(("127.0.0.1", port), timeout=3) as peer:
                        peer.sendall(
                            (
                                f"POST /api/v1/knowledge-bases HTTP/1.1\r\nHost: localhost\r\n"
                                f"{auth}Content-Type: application/json\r\nContent-Length: 512\r\n"
                                "Connection: close\r\n\r\n"
                            ).encode()
                        )
                        first = peer.recv(4096)
                    assert first.startswith(b"HTTP/1.1 401")
                    report["checks"].append({"case": mode, "status": 401, "body_sent_bytes": 0})
                headers = {"Authorization": f"Bearer {token}"}
                invalid = client.post(
                    "/api/v1/knowledge-bases",
                    headers={**headers, "Content-Type": "application/json"},
                    content=b"{",
                )
                assert invalid.status_code == 422
                report["checks"].append({"case": "authorized_invalid_json", "status": 422})
                created = client.post(
                    "/api/v1/knowledge-bases", headers=headers, json={"name": "B05-B1 TCP"}
                )
                assert created.status_code == 201
                kb_id = created.json()["id"]
                restored = client.get(f"/api/v1/knowledge-bases/{kb_id}", headers=headers)
                assert restored.status_code == 200 and restored.json()["id"] == kb_id
                report["checks"].append(
                    {"case": "authorized_storage", "status": 201, "kb_id": kb_id}
                )
        with sqlite3.connect(store / "metadata.sqlite3") as database:
            assert database.execute(
                "SELECT id FROM knowledge_bases WHERE id=?", (kb_id,)
            ).fetchone()
        assert token not in log.read_text(encoding="utf-8")
        report.update(
            status="passed",
            tests=6,
            failed=0,
            skipped=0,
            embedding_enabled=False,
            llm_mode="disabled",
            host_binding="127.0.0.1",
            lifespan_shutdown_completed=True,
            runtime_data_dir=str(store),
        )
    except BaseException as error:
        report.update(status="failed", error_type=type(error).__name__)
        raise
    finally:
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
