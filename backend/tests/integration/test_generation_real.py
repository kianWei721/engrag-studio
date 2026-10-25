"""真实模型、真实 Qdrant、真实 SQLite 与认证 API 的索引发布闭环。"""

import json
import os
import resource
import secrets
import time
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from qdrant_client import QdrantClient

from engrag.core.config import Settings
from engrag.main import create_app


@pytest.mark.embedding
@pytest.mark.qdrant
def test_real_model_generation_publication_api(tmp_path):
    report_path = Path(__file__).resolve().parents[3] / ".cache/test-results/b03-b-real.json"
    report = {"status": "running", "kind": "real_embedding_qdrant_sqlite_authenticated_api"}
    report_path.write_text(json.dumps(report))
    token = secrets.token_urlsafe(32)
    app = create_app(
        Settings(
            data_dir=tmp_path / "store",
            access_token=SecretStr(token),
            qdrant_url=os.environ["ENGRAG_TEST_QDRANT_URL"],
            embedding_enabled=True,
        )
    )
    prefix = "engrag_test_b03_" + uuid4().hex + "_"
    collections = set()
    external = QdrantClient(url=os.environ["ENGRAG_TEST_QDRANT_URL"], timeout=10, trust_env=False)
    started = time.perf_counter()
    try:
        with TestClient(app) as api:
            app.state.index_service.collection_prefix = prefix
            assert (
                api.post("/api/v1/knowledge-bases", json={"name": "禁止未认证"}).status_code == 401
            )
            api.headers.update({"Authorization": f"Bearer {token}"})
            created = api.post("/api/v1/knowledge-bases", json={"name": "真实索引冒烟"})
            assert created.status_code == 201
            base = "/api/v1/knowledge-bases/" + created.json()["id"]
            first = api.post(
                base + "/documents?filename=orders.md",
                content=(
                    "# 订单事务\nJava 订单服务使用数据库事务保证库存扣减与订单创建一致。"
                ).encode(),
            )
            assert first.status_code == 201
            build = api.post(base + "/index-builds", json={"request_id": str(uuid4())})
            assert build.status_code == 200, build.text
            first_generation = build.json()["generation"]
            collections.add(first_generation["collection_name"])
            assert build.json()["state"] == "published"
            evidence = api.post(base + "/indexes/search", json={"query": "订单库存如何保持一致？"})
            assert evidence.status_code == 200, evidence.text
            assert evidence.json()["generation_id"] == first_generation["id"]
            assert evidence.json()["hits"][0]["revision_id"] == first.json()["revision"]["id"]
            assert "数据库事务" in evidence.json()["hits"][0]["text"]
            changed = api.post(
                base + "/documents?filename=orders.md",
                content="# 新版订单\nJava 订单创建通过事务发件箱可靠发送库存事件。".encode(),
            )
            assert changed.status_code == 201
            lagging = api.post(base + "/indexes/search", json={"query": "订单库存如何保持一致？"})
            assert lagging.status_code == 200
            assert lagging.json()["index_outdated"]
            assert lagging.json()["hits"][0]["revision_id"] == first.json()["revision"]["id"]
            second = api.post(base + "/index-builds", json={"request_id": str(uuid4())})
            assert second.status_code == 200, second.text
            second_generation = second.json()["generation"]
            collections.add(second_generation["collection_name"])
            assert second_generation["id"] != first_generation["id"]
            final = api.post(base + "/indexes/search", json={"query": "订单库存事件如何发送？"})
            assert final.status_code == 200
            assert final.json()["hits"][0]["revision_id"] == changed.json()["revision"]["id"]
            gc = api.post(base + "/index-generations/" + first_generation["id"] + "/collect")
            assert gc.status_code == 200, gc.text
            assert gc.json()["state"] == "collected"
            report.update(
                status="passed",
                first_generation=first_generation,
                second_generation=second_generation,
                first_evidence=evidence.json(),
                outdated_evidence=lagging.json(),
                final_evidence=final.json(),
                elapsed_seconds=time.perf_counter() - started,
                peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            )
    except BaseException as exc:
        report.update(status="failed", error_type=type(exc).__name__)
        raise
    finally:
        try:
            # 仅清理本测试独有前缀的集合；不触碰正式集合、容器或卷。
            for name in collections:
                assert name.startswith(prefix)
                assert external.delete_collection(name)
        finally:
            external.close()
            report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2))
