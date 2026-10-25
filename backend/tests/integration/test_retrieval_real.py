"""固定人工确认20题，真实本地Embedding、Qdrant和认证API评测。"""

import gc
import hashlib
import json
import os
import platform
import resource
import secrets
import time
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from qdrant_client import QdrantClient
from sqlalchemy import func, select

from engrag.core.config import Settings
from engrag.evaluation.retrieval import evaluate_cases
from engrag.main import create_app
from engrag.modules.indexing.models import IndexBuild, IndexGeneration
from engrag.modules.knowledge.models import Document, ImportAttempt


@pytest.mark.embedding
@pytest.mark.qdrant
def test_fixed_20_cases_real_dense_retrieval(tmp_path):
    gc.collect()
    root = Path(__file__).resolve().parents[3]
    dataset_path = root / "evals/datasets/dense-retrieval-v1.json"
    raw = dataset_path.read_bytes()
    dataset = json.loads(raw)
    output = root / "evals/results/b04-dense-v1.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    report = {"status": "running", "kind": "real_e5_qdrant_sqlite_20_case_retrieval"}
    output.write_text(json.dumps(report), encoding="utf-8")
    token = secrets.token_urlsafe(32)
    app = create_app(
        Settings(
            data_dir=tmp_path / "store",
            access_token=SecretStr(token),
            embedding_enabled=True,
            qdrant_url=os.environ["ENGRAG_TEST_QDRANT_URL"],
        )
    )
    prefix = "engrag_b04_" + uuid4().hex + "_"
    external = QdrantClient(url=os.environ["ENGRAG_TEST_QDRANT_URL"], timeout=10, trust_env=False)
    collections = set()
    started = time.perf_counter()
    try:
        with TestClient(app) as api:
            index = app.state.index_service
            index.collection_prefix = prefix
            api.headers.update({"Authorization": f"Bearer {token}"})
            kb_ids = {}
            for key in sorted({d["kb"] for d in dataset["documents"]}):
                response = api.post("/api/v1/knowledge-bases", json={"name": f"b04-{key}"})
                assert response.status_code == 201
                kb_ids[key] = response.json()["id"]
            document_ids = {}
            for doc in dataset["documents"]:
                response = api.post(
                    f"/api/v1/knowledge-bases/{kb_ids[doc['kb']]}/documents",
                    params={"filename": doc["filename"]},
                    content=doc["content"].encode(),
                )
                assert response.status_code == 201, response.text
                document_ids[doc["id"]] = response.json()["document_id"]
            generations = {}
            for key, kb in kb_ids.items():
                response = api.post(
                    f"/api/v1/knowledge-bases/{kb}/index-builds", json={"request_id": str(uuid4())}
                )
                assert response.status_code == 200, response.text
                generations[key] = response.json()["generation"]
                collections.add(generations[key]["collection_name"])

            def state():
                with index.knowledge.db.sessions() as session:
                    counts = {
                        model.__tablename__: session.scalar(select(func.count()).select_from(model))
                        for model in (Document, ImportAttempt, IndexBuild, IndexGeneration)
                    }
                return {
                    "counts": counts,
                    "active": {key: index.active(kb) for key, kb in kb_ids.items()},
                }

            before = state()
            report = evaluate_cases(api, dataset, kb_ids, document_ids, forbidden_values=(token,))
            after = state()
            report.update(
                kind="real_e5_qdrant_sqlite_20_case_retrieval",
                generations=generations,
                dataset_file_sha256=hashlib.sha256(raw).hexdigest(),
                model=index.embedding.identity,
                runtime=platform.platform(),
                python=platform.python_version(),
                side_effects_detected=before != after,
                elapsed_seconds=time.perf_counter() - started,
                peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            )
            output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            assert before == after
            assert len(report["cases"]) == 20
            assert report["metrics"]["answerable_count"] == 12
            assert report["metrics"]["hit_count_at5"] >= 10
            assert report["metrics"]["failed_case_count"] == 0
            assert report["metrics"]["scope_cases_passed"] == 2
            assert report["metrics"]["injection_boundary_cases_passed"] == 2
            assert all(
                row["result"]["generation_id"] == generations[row["knowledge_base"]]["id"]
                for row in report["cases"]
            )
            report["status"] = "passed"
            index._embedding = None
    except BaseException as error:
        report.update(status="failed", error_type=type(error).__name__)
        raise
    finally:
        try:
            # 唯一前缀只属于本次测试；失败时也找回已创建但尚未写入报告的集合。
            for collection in external.get_collections().collections:
                if collection.name.startswith(prefix):
                    collections.add(collection.name)
            for name in collections:
                assert name.startswith(prefix)
                assert external.delete_collection(name)
        finally:
            external.close()
            output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
