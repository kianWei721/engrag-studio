"""真实服务验证数值向量存储；不代表 Embedding 语义质量。"""

import os
from uuid import uuid4

import pytest
from qdrant_client import QdrantClient

from engrag.adapters.vector.qdrant import DensePoint, IndexScope, QdrantVectorIndex


@pytest.mark.qdrant
def test_real_dense_storage_scope_ranking_idempotency_and_readback() -> None:
    collection = f"engrag_test_{uuid4().hex}"
    created = False
    client = QdrantClient(
        url=os.environ.get("ENGRAG_TEST_QDRANT_URL", "http://127.0.0.1:6333"),
        timeout=5,
        trust_env=False,
    )
    try:
        index = QdrantVectorIndex(client, collection, 3)
        index.create_collection()
        created = True
        scope = IndexScope(uuid4(), uuid4())
        other_knowledge_base = IndexScope(uuid4(), scope.generation_id)
        other_generation = IndexScope(scope.knowledge_base_id, uuid4())
        chunks = [uuid4(), uuid4(), uuid4()]
        points = [
            DensePoint(chunks[0], (1.0, 0.0, 0.0), {"title": "文档甲", "line": 1, "ok": True}),
            DensePoint(chunks[1], (0.0, 1.0, 0.0), {"title": "文档乙", "ratio": 0.5}),
            DensePoint(chunks[2], (0.0, 0.0, 1.0), {"title": "文档丙", "optional": None}),
        ]
        index.upsert(scope, points)
        index.upsert(
            other_knowledge_base,
            [DensePoint(chunks[0], (1.0, 0.0, 0.0), {"title": "另一知识库"})],
        )
        index.upsert(
            other_generation,
            [DensePoint(chunks[0], (1.0, 0.0, 0.0), {"title": "另一索引代"})],
        )
        index.upsert(scope, points)

        assert index.count(scope) == 3
        assert index.count(other_knowledge_base) == 1
        assert index.count(other_generation) == 1
        assert client.count(collection_name=collection, exact=True).count == 5
        hits = index.search(scope, (1.0, 0.3, 0.1), limit=3)
        assert [hit.chunk_id for hit in hits] == chunks
        assert hits[0].score > hits[1].score > hits[2].score
        assert [hit.metadata for hit in hits] == [point.metadata for point in points]
        assert index.search(other_knowledge_base, (1.0, 0.0, 0.0))[0].metadata == {
            "title": "另一知识库"
        }
        assert index.search(other_generation, (1.0, 0.0, 0.0))[0].metadata == {
            "title": "另一索引代"
        }
        assert index.search(IndexScope(uuid4(), uuid4()), (1.0, 0.0, 0.0)) == []

        records, next_offset = client.scroll(
            collection_name=collection, limit=20, with_payload=True, with_vectors=True
        )
        assert next_offset is None
        assert len({str(record.id) for record in records}) == 5
        original = {
            record.payload["chunk_id"]: record
            for record in records
            if record.payload["knowledge_base_id"] == str(scope.knowledge_base_id)
            and record.payload["generation_id"] == str(scope.generation_id)
        }
        for point in points:
            record = original[str(point.chunk_id)]
            assert record.vector == pytest.approx(point.vector)
            assert record.payload == {
                **point.metadata,
                "chunk_id": str(point.chunk_id),
                "knowledge_base_id": str(scope.knowledge_base_id),
                "generation_id": str(scope.generation_id),
            }
    finally:
        try:
            if created:
                # 只回收本次明确创建成功的唯一集合，不触碰其他集合或 Docker 资源。
                assert client.delete_collection(collection_name=collection) is True
        finally:
            client.close()
