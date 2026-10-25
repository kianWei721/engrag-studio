"""真实退出中断构建，重新打开同一数据库后只能显式恢复。"""

import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from qdrant_client import QdrantClient
from test_index_builds import FakeEmbedding, seed

from engrag.core.config import Settings
from engrag.modules.indexing.models import IndexGeneration
from engrag.modules.indexing.service import IndexService
from engrag.modules.knowledge.service import KnowledgeService


@pytest.mark.qdrant
def test_actual_process_exit_between_vector_write_and_sqlite_publish(tmp_path):
    root = tmp_path / "restart-store"
    url = os.environ["ENGRAG_TEST_QDRANT_URL"]
    prefix = "engrag_restart_" + uuid4().hex + "_"
    request = str(uuid4())
    client = QdrantClient(url=url, timeout=10, trust_env=False)
    knowledge = KnowledgeService(Settings(data_dir=root))
    index = IndexService(knowledge, client, FakeEmbedding(), collection_prefix=prefix)
    kb = knowledge.create_knowledge_base("实际退出恢复")["id"]
    report = {"status": "running", "kind": "real_process_exit_after_qdrant_before_sqlite_publish"}
    target = Path(__file__).resolve().parents[3] / ".cache/test-results/b03-c-process-restart.json"
    collection = None
    try:
        seed(knowledge, kb, "已发布内容A")
        old = index.build(kb, str(uuid4()))["generation"]
        collection = old["collection_name"]
        seed(knowledge, kb, "待发布内容B")
        knowledge.close()
        knowledge = None
        code = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from test_index_builds import FakeEmbedding
from engrag.core.config import Settings
from engrag.modules.knowledge.service import KnowledgeService
from engrag.modules.indexing.service import IndexService
from qdrant_client import QdrantClient
knowledge = KnowledgeService(Settings(data_dir=Path(sys.argv[2])))
client = QdrantClient(url=sys.argv[3], timeout=10, trust_env=False)
index = IndexService(knowledge, client, FakeEmbedding(), collection_prefix=sys.argv[6])
index._publish = lambda *args: os._exit(23)
index.build(sys.argv[4], sys.argv[5])
"""
        process = subprocess.run(
            [
                sys.executable,
                "-c",
                code,
                str(Path(__file__).parent),
                str(root),
                url,
                kb,
                request,
                prefix,
            ],
            capture_output=True,
            text=True,
            timeout=90,
        )
        assert process.returncode == 23, process.stderr
        knowledge = KnowledgeService(Settings(data_dir=root))
        index = IndexService(knowledge, client, FakeEmbedding(), collection_prefix=prefix)
        interrupted = index.get_build(kb, request)
        assert interrupted["state"] == interrupted["generation"]["state"] == "interrupted"
        assert index.active(kb)["generation"]["id"] == old["id"]
        with index.response_gate:
            assert index.search_locked(kb, "内容")["hits"][0]["text"] == "已发布内容A"
        with knowledge.db.sessions() as session:
            generation = session.get(IndexGeneration, interrupted["generation"]["id"])
        existing_count = index._index(generation).count(index._scope(generation))
        assert existing_count == interrupted["generation"]["expected_points"]
        resumed = index.build(kb, request)
        assert resumed["state"] == "published" and resumed["attempts"] == 2
        assert index._index(generation).count(index._scope(generation)) == existing_count
        report.update(
            status="passed",
            exit_code=process.returncode,
            interrupted=interrupted,
            resumed=resumed,
            old_generation=old["id"],
            existing_point_count=existing_count,
        )
    except BaseException as exc:
        report.update(status="failed", error_type=type(exc).__name__)
        raise
    finally:
        try:
            if collection:
                assert collection.startswith(prefix)
                assert client.delete_collection(collection)
        finally:
            if knowledge is not None:
                knowledge.close()
            client.close()
            target.write_text(json.dumps(report, ensure_ascii=False, indent=2))
