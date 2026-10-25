"""真实 SQLite 与官方 SDK 本地模式测试；Fake Embedding 不用于质量验收。"""

import hashlib
import math
from uuid import uuid4

import pytest
from qdrant_client import QdrantClient
from sqlalchemy import select

from engrag.adapters.embedding.e5 import fingerprint
from engrag.core.config import Settings
from engrag.core.errors import APIError
from engrag.modules.indexing.models import IndexBuild, IndexGeneration
from engrag.modules.indexing.service import IndexService
from engrag.modules.knowledge.models import Chunk, ChunkSet
from engrag.modules.knowledge.service import KnowledgeService


class FakeEmbedding:
    identity = {
        "model_id": "test-only",
        "dimension": 3,
        "max_tokens": 40,
        "tokenizer_id": "fake-characters-v1",
        "query_prefix": "query: ",
        "passage_prefix": "passage: ",
        "normalization": "l2",
    }

    def token_count(self, text, kind="passage"):
        return len(text) + len(kind) + 4

    def encode(self, texts, kind):
        result = []
        for text in texts:
            assert self.token_count(text, kind) <= self.identity["max_tokens"]
            values = [v + 1 for v in hashlib.sha256(text.encode()).digest()[:3]]
            norm = math.sqrt(sum(v * v for v in values))
            result.append(tuple(v / norm for v in values))
        return result


@pytest.fixture
def indexing(tmp_path):
    knowledge = KnowledgeService(Settings(data_dir=tmp_path / "store"))
    client = QdrantClient(":memory:")
    index = IndexService(knowledge, client, FakeEmbedding())
    kb = knowledge.create_knowledge_base("测试索引")["id"]
    try:
        yield index, knowledge, kb
    finally:
        client.close()
        knowledge.close()


def seed(knowledge, kb, text="# 事务\r\nJava订单事务与库存。\n```java\nclass Order {}\n```\n"):
    return knowledge.ingest(kb, "orders.md", text.encode())


def test_snapshot_publish_reuse_and_coordinates(indexing):
    index, knowledge, kb = indexing
    source = seed(knowledge, kb)
    request = str(uuid4())
    built = index.build(kb, request)
    generation = built["generation"]
    assert built["state"] == generation["state"] == "published"
    assert generation["corpus_revision"] == 1
    assert index.build(kb, request)["attempts"] == 1
    second = index.build(kb, str(uuid4()))
    assert second["generation"]["id"] == generation["id"]
    assert second["attempts"] == 0
    set_id = generation["members"][0]["chunk_set_id"]
    assert set_id != str(source["chunk_set"]["id"])
    chunks = knowledge.chunks(kb, str(source["revision"]["id"]), set_id, 0, 200)["items"]
    assert all(index.embedding.token_count(c["text"]) <= 40 for c in chunks)
    assert all(
        c["text"]
        == knowledge.source(kb, str(source["revision"]["id"]))[
            c["start_byte"] : c["end_byte"]
        ].decode()
        for c in chunks
    )
    with index.response_gate:
        evidence = index.search_locked(kb, "Java事务")
    assert evidence["generation_id"] == generation["id"]
    assert evidence["hits"]
    assert not evidence["index_outdated"]


def test_prepare_is_not_visible_then_publish_and_gc(indexing):
    index, knowledge, kb = indexing
    seed(knowledge, kb)
    first = index.build(kb, str(uuid4()))["generation"]
    seed(knowledge, kb, "新版本的订单事务")
    request = str(uuid4())
    prepared = index.build(kb, request, publish=False)
    assert prepared["state"] == "ready"
    assert index.active(kb)["generation"]["id"] == first["id"]
    assert index.active(kb)["index_outdated"]
    with index.response_gate:
        old = index.search_locked(kb, "Java事务")
    assert old["hits"][0]["revision_id"] == first["members"][0]["revision_id"]
    assert index.publish(kb, request)["state"] == "published"
    assert index.collect(kb, first["id"])["state"] == "collected"
    assert index.collect(kb, first["id"])["state"] == "collected"
    with pytest.raises(APIError, match="禁止回收"):
        index.collect(kb, prepared["generation"]["id"])


def test_invalidation_blocks_source_chunks_and_candidates_then_restore(indexing):
    index, knowledge, kb = indexing
    source = seed(knowledge, kb)
    built = index.build(kb, str(uuid4()))
    revision = str(source["revision"]["id"])
    doc = source["document_id"]
    assert index.invalidate(kb, doc)["corpus_revision"] == 2
    assert index.invalidate(kb, doc)["corpus_revision"] == 2
    with pytest.raises(APIError) as failure:
        knowledge.source(kb, revision)
    assert failure.value.status == 410
    with pytest.raises(APIError):
        knowledge.chunks(kb, revision, source["chunk_set"]["id"], 0, 10)
    with index.response_gate:
        assert index.search_locked(kb, "Java")["hits"] == []
    restored = seed(knowledge, kb)
    assert restored["revision_reused"] and restored["head_changed"]
    assert knowledge.get_knowledge_base(kb)["corpus_revision"] == 3
    again = index.build(kb, str(uuid4()))
    assert again["generation"]["id"] != built["generation"]["id"]


def test_empty_snapshot_is_publishable(indexing):
    index, _, kb = indexing
    built = index.build(kb, str(uuid4()))
    assert built["generation"]["expected_points"] == 0
    with index.response_gate:
        assert index.search_locked(kb, "空知识库")["hits"] == []


def test_generation_identity_is_frozen_and_wrong_scope_hidden(indexing):
    index, knowledge, kb = indexing
    seed(knowledge, kb)
    request = str(uuid4())
    built = index.build(kb, request)
    from sqlalchemy.exc import IntegrityError

    with pytest.raises(IntegrityError), knowledge.db.sessions.begin() as session:
        generation = session.get(IndexGeneration, built["generation"]["id"])
        generation.snapshot_json = "[]"
    other = knowledge.create_knowledge_base("别的库")["id"]
    with pytest.raises(APIError) as failure:
        index.get_build(other, request)
    assert failure.value.status == 404
    with knowledge.db.sessions() as session:
        assert len(list(session.scalars(select(IndexBuild)))) == 1
        assert len(list(session.scalars(select(ChunkSet)))) == 2
        assert len(list(session.scalars(select(Chunk)))) > 0


def test_embedding_identity_changes_use_separate_collection(indexing):
    index, knowledge, kb = indexing
    seed(knowledge, kb)
    first = index.build(kb, str(uuid4()))["generation"]
    index._embedding.identity = {**FakeEmbedding.identity, "model_id": "other-model"}
    assert fingerprint(index.embedding.identity) != first["embedding_fingerprint"]
    second = index.build(kb, str(uuid4()))["generation"]
    assert first["collection_name"] != second["collection_name"]
    assert first["id"] != second["id"]


def test_existing_collection_with_wrong_dimension_is_not_reused(indexing):
    from qdrant_client import models

    index, knowledge, kb = indexing
    seed(knowledge, kb)
    request = str(uuid4())
    generation = index._plan(kb, request)
    index.client.create_collection(
        generation.collection_name,
        vectors_config=models.VectorParams(size=2, distance=models.Distance.COSINE),
    )
    with pytest.raises(APIError):
        index.build(kb, request)
    assert index.active(kb)["generation"] is None
    assert index.client.get_collection(generation.collection_name).config.params.vectors.size == 2
