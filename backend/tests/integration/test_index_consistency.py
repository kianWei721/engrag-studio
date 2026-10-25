"""故障注入与一致性；Fake 编码器不代表真实模型质量。"""

import asyncio
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from qdrant_client import QdrantClient
from sqlalchemy import event
from sqlalchemy.exc import OperationalError
from test_index_builds import FakeEmbedding, seed

from engrag.adapters.vector.qdrant import QdrantVectorIndex
from engrag.core.config import Settings
from engrag.core.errors import APIError
from engrag.modules.indexing.api import EvidenceResponse, SearchInput
from engrag.modules.indexing.models import IndexGeneration
from engrag.modules.indexing.service import IndexService
from engrag.modules.knowledge.service import KnowledgeService


@pytest.fixture
def indexing(tmp_path):
    knowledge = KnowledgeService(Settings(data_dir=tmp_path / "store"))
    client = QdrantClient(":memory:")
    index = IndexService(knowledge, client, FakeEmbedding())
    kb = knowledge.create_knowledge_base("一致性测试")["id"]
    try:
        yield index, knowledge, kb
    finally:
        client.close()
        knowledge.close()


def current_id(index, kb):
    value = index.active(kb)["generation"]
    return value["id"] if value else None


def test_embedding_failure_does_not_publish_and_retry_is_explicit(indexing, monkeypatch):
    index, knowledge, kb = indexing
    seed(knowledge, kb)
    old = index.build(kb, str(uuid4()))["generation"]
    seed(knowledge, kb, "新版文档内容")
    request = str(uuid4())
    original = index.embedding.encode
    monkeypatch.setattr(index.embedding, "encode", lambda *a: (_ for _ in ()).throw(RuntimeError()))
    with pytest.raises(APIError) as failure:
        index.build(kb, request)
    assert failure.value.status == 503
    assert index.get_build(kb, request)["state"] == "failed"
    assert current_id(index, kb) == old["id"]
    monkeypatch.setattr(index.embedding, "encode", original)
    assert index.build(kb, request)["state"] == "published"
    assert index.get_build(kb, request)["attempts"] == 2


@pytest.mark.parametrize(
    "invalid", [[], [(0.0, 0.0, 0.0)], [(float("nan"), 1.0, 2.0)], [(1.0, 2.0)]]
)
def test_invalid_embedding_outputs_never_publish(indexing, monkeypatch, invalid):
    index, knowledge, kb = indexing
    seed(knowledge, kb, "短文档")
    monkeypatch.setattr(index.embedding, "encode", lambda *a: invalid)
    with pytest.raises(APIError):
        index.build(kb, str(uuid4()))
    assert current_id(index, kb) is None


def test_sqlite_publication_failure_rolls_back_but_preserves_vectors(indexing):
    index, knowledge, kb = indexing
    seed(knowledge, kb)
    first = index.build(kb, str(uuid4()))["generation"]
    seed(knowledge, kb, "新的数据库事务文档")
    request = str(uuid4())

    def reject_publish(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("UPDATE active_indexes"):
            raise OperationalError("injected publish failure", None, Exception())

    event.listen(knowledge.db.engine, "before_cursor_execute", reject_publish)
    try:
        with pytest.raises(APIError):
            index.build(kb, request)
    finally:
        event.remove(knowledge.db.engine, "before_cursor_execute", reject_publish)
    assert current_id(index, kb) == first["id"]
    failed = index.get_build(kb, request)["generation"]
    with knowledge.db.sessions() as session:
        stored = session.get(IndexGeneration, failed["id"])
    assert index._index(stored).count(index._scope(stored)) == failed["expected_points"]
    assert index.build(kb, request)["state"] == "published"


def test_commit_succeeded_then_ack_lost_is_reconciled(indexing, monkeypatch):
    index, knowledge, kb = indexing
    seed(knowledge, kb)
    original = index._publish

    def lose_ack(*args):
        original(*args)
        raise OSError("injected acknowledgement loss")

    monkeypatch.setattr(index, "_publish", lose_ack)
    request = str(uuid4())
    assert index.build(kb, request)["state"] == "published"
    assert current_id(index, kb) == index.get_build(kb, request)["generation"]["id"]


def test_unknown_commit_result_preserves_intent_until_recovery(indexing, monkeypatch):
    index, knowledge, kb = indexing
    seed(knowledge, kb)
    original_sessions = knowledge.db.sessions

    def unavailable(*a, **k):
        raise OperationalError("injected read failure", None, Exception())

    def fail_publish(*args):
        monkeypatch.setattr(knowledge.db, "sessions", unavailable)
        raise OSError("injected connection loss")

    monkeypatch.setattr(index, "_publish", fail_publish)
    request = str(uuid4())
    with pytest.raises(APIError) as failure:
        index.build(kb, request)
    assert failure.value.code == "INDEX_RESULT_UNCONFIRMED"
    monkeypatch.setattr(knowledge.db, "sessions", original_sessions)
    assert index.get_build(kb, request)["state"] == "ready"
    index.recover()
    assert index.get_build(kb, request)["state"] == "interrupted"
    assert current_id(index, kb) is None


def test_update_during_build_rejects_stale_publication(indexing, monkeypatch):
    index, knowledge, kb = indexing
    seed(knowledge, kb)
    first = index.build(kb, str(uuid4()))["generation"]
    seed(knowledge, kb, "用于构建的版本B")
    original = index.embedding.encode
    changed = False

    def update_while_encoding(texts, kind):
        nonlocal changed
        if not changed:
            changed = True
            seed(knowledge, kb, "构建时更新成版本C")
        return original(texts, kind)

    monkeypatch.setattr(index.embedding, "encode", update_while_encoding)
    request = str(uuid4())
    with pytest.raises(APIError) as failure:
        index.build(kb, request)
    assert failure.value.code == "STALE_SNAPSHOT"
    assert current_id(index, kb) == first["id"]
    assert index.get_build(kb, request)["state"] == "stale"


def test_old_generation_remains_queryable_during_new_embedding(indexing, monkeypatch):
    index, knowledge, kb = indexing
    seed(knowledge, kb)
    old = index.build(kb, str(uuid4()))["generation"]
    seed(knowledge, kb, "新版文档")
    entered, proceed = threading.Event(), threading.Event()
    original = index.embedding.encode

    def paused(texts, kind):
        if kind == "passage":
            entered.set()
            assert proceed.wait(5)
        return original(texts, kind)

    monkeypatch.setattr(index.embedding, "encode", paused)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(index.build, kb, str(uuid4()))
        try:
            assert entered.wait(5)
            with pytest.raises(APIError) as failure:
                index.build(kb, str(uuid4()))
            assert failure.value.code == "INDEX_BUILD_BUSY"
            with index.response_gate:
                evidence = index.search_locked(kb, "查询")
            assert evidence["generation_id"] == old["id"] and evidence["hits"]
        finally:
            proceed.set()
        assert pending.result(5)["state"] == "published"


def test_a_b_a_has_new_corpus_identity_and_rejects_old_ready_build(indexing):
    index, knowledge, kb = indexing
    source = seed(knowledge, kb, "内容A")
    first = index.build(kb, str(uuid4()))["generation"]
    seed(knowledge, kb, "内容B")
    request = str(uuid4())
    pending = index.build(kb, request, publish=False)["generation"]
    restored = seed(knowledge, kb, "内容A")
    assert restored["revision"]["id"] == source["revision"]["id"]
    with pytest.raises(APIError) as failure:
        index.publish(kb, request)
    assert failure.value.code == "STALE_SNAPSHOT"
    third = index.build(kb, str(uuid4()))["generation"]
    assert len({first["fingerprint"], pending["fingerprint"], third["fingerprint"]}) == 3
    assert third["id"] != first["id"]
    assert third["corpus_revision"] == 3


def test_base_generation_compare_and_swap_rejects_competing_ready_build(indexing):
    index, knowledge, kb = indexing
    seed(knowledge, kb)
    first, second = str(uuid4()), str(uuid4())
    index.build(kb, first, publish=False)
    index.build(kb, second, publish=False)
    index.publish(kb, first)
    with pytest.raises(APIError) as failure:
        index.publish(kb, second)
    assert failure.value.code == "STALE_SNAPSHOT"


def test_retry_of_outdated_intent_is_recorded_stale(indexing):
    index, knowledge, kb = indexing
    seed(knowledge, kb, "内容A")
    request = str(uuid4())
    index.build(kb, request, publish=False)
    seed(knowledge, kb, "内容B")
    with pytest.raises(APIError) as failure:
        index.build(kb, request)
    assert failure.value.code == "STALE_SNAPSHOT"
    assert index.get_build(kb, request)["state"] == "stale"


def test_invalidated_candidates_are_filtered_before_top_k(indexing):
    index, knowledge, kb = indexing
    first = seed(knowledge, kb, "第一文档")
    second = knowledge.ingest(kb, "other.txt", "第二文档".encode())
    index.build(kb, str(uuid4()))
    with index.response_gate:
        best = index.search_locked(kb, "查询", limit=1)["hits"][0]
    removed = first if best["document_id"] == first["document_id"] else second
    kept = second if removed is first else first
    index.invalidate(kb, removed["document_id"])
    with index.response_gate:
        hits = index.search_locked(kb, "查询", limit=1)["hits"]
    assert len(hits) == 1 and hits[0]["document_id"] == kept["document_id"]


def test_missing_active_vectors_fail_closed(indexing):
    index, knowledge, kb = indexing
    seed(knowledge, kb)
    built = index.build(kb, str(uuid4()))
    with knowledge.db.sessions() as session:
        generation = session.get(IndexGeneration, built["generation"]["id"])
    index._index(generation).delete_scope(index._scope(generation))
    with index.response_gate, pytest.raises(APIError) as failure:
        index.search_locked(kb, "查询")
    assert failure.value.status == 503


def test_wrong_model_query_is_rejected(indexing):
    index, knowledge, kb = indexing
    seed(knowledge, kb)
    index.build(kb, str(uuid4()))
    index._embedding.identity = {**FakeEmbedding.identity, "model_id": "incompatible"}
    with index.response_gate, pytest.raises(APIError) as failure:
        index.search_locked(kb, "查询")
    assert failure.value.code == "EMBEDDING_MISMATCH"


def test_new_request_rebuilds_missing_active_vectors_without_false_success(indexing):
    index, knowledge, kb = indexing
    seed(knowledge, kb)
    request = str(uuid4())
    first = index.build(kb, request)["generation"]
    with knowledge.db.sessions() as session:
        generation = session.get(IndexGeneration, first["id"])
    index._index(generation).delete_scope(index._scope(generation))
    with pytest.raises(APIError) as failure:
        index.build(kb, request)
    assert failure.value.code == "INDEX_REPLAY_UNAVAILABLE"
    repaired = index.build(kb, str(uuid4()))["generation"]
    assert repaired["id"] != first["id"] and repaired["fingerprint"] == first["fingerprint"]
    assert repaired["state"] == "published"
    with index.response_gate:
        assert index.search_locked(kb, "查询")["hits"]


def test_gc_failure_is_retryable_and_keeps_active_generation(indexing, monkeypatch):
    index, knowledge, kb = indexing
    seed(knowledge, kb)
    first = index.build(kb, str(uuid4()))["generation"]
    seed(knowledge, kb, "新版文档")
    active = index.build(kb, str(uuid4()))["generation"]
    original = QdrantVectorIndex.delete_scope
    monkeypatch.setattr(
        QdrantVectorIndex, "delete_scope", lambda *a: (_ for _ in ()).throw(OSError())
    )
    with pytest.raises(APIError):
        index.collect(kb, first["id"])
    with knowledge.db.sessions() as session:
        assert session.get(IndexGeneration, first["id"]).state == "gc_pending"
    assert current_id(index, kb) == active["id"]
    monkeypatch.setattr(QdrantVectorIndex, "delete_scope", original)
    assert index.collect(kb, first["id"])["state"] == "collected"


def test_unpublished_failed_generation_gc_is_exact_scope(indexing, monkeypatch):
    index, knowledge, kb = indexing
    seed(knowledge, kb)
    first = index.build(kb, str(uuid4()))["generation"]
    seed(knowledge, kb, "新版本")
    request = str(uuid4())
    monkeypatch.setattr(index, "_publish", lambda *a: (_ for _ in ()).throw(OSError()))
    with pytest.raises(APIError):
        index.build(kb, request)
    failed = index.get_build(kb, request)["generation"]
    assert failed["collection_name"] == first["collection_name"]
    index.collect(kb, failed["id"])
    with index.response_gate:
        assert index.search_locked(kb, "查询")["hits"]
    with pytest.raises(APIError):
        index.build(kb, request)


def test_response_boundary_blocks_invalidation_and_cancellation_releases_gate(indexing):
    index, knowledge, kb = indexing
    document = seed(knowledge, kb)
    generation = index.build(kb, str(uuid4()))["generation"]

    async def exercise(cancel):
        response = EvidenceResponse(index, kb, SearchInput(query="查询"))
        sending, finish = asyncio.Event(), asyncio.Event()
        messages = []

        async def send(message):
            messages.append(message)
            if message["type"] == "http.response.start":
                sending.set()
                await finish.wait()

        task = asyncio.create_task(response({"type": "http"}, None, send))
        await asyncio.wait_for(sending.wait(), 5)
        assert index.response_gate.locked()
        with ThreadPoolExecutor(max_workers=1) as pool:
            invalidation = pool.submit(index.invalidate, kb, document["document_id"])
            await asyncio.sleep(0.05)
            assert not invalidation.done()
            if cancel:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                finish.set()
                await task
                assert generation["id"].encode() in messages[-1]["body"]
            await asyncio.to_thread(invalidation.result, 5)
        assert not index.response_gate.locked()

    asyncio.run(exercise(False))
    seed(knowledge, kb)
    asyncio.run(exercise(True))


def test_cancel_while_waiting_for_response_gate_does_not_leak(indexing):
    index, knowledge, kb = indexing
    seed(knowledge, kb)
    index.build(kb, str(uuid4()))

    async def exercise():
        response = EvidenceResponse(index, kb, SearchInput(query="查询"))

        async def send(message):
            raise AssertionError("取消的请求不能发送证据")

        index.response_gate.acquire()
        task = asyncio.create_task(response({"type": "http"}, None, send))
        try:
            await asyncio.sleep(0.05)
            task.cancel()
            await asyncio.sleep(0.05)
            assert not task.done()
        finally:
            index.response_gate.release()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 5)
        assert not index.response_gate.locked()

    asyncio.run(exercise())


def test_source_corruption_is_rejected_before_vector_write(indexing, monkeypatch):
    index, knowledge, kb = indexing
    seed(knowledge, kb)
    original = knowledge.storage.read_blob

    def corrupt_read(*args):
        return original(*args) + b"tampered"

    monkeypatch.setattr(knowledge.storage, "read_blob", corrupt_read)
    with pytest.raises(APIError):
        index.build(kb, str(uuid4()))
    assert current_id(index, kb) is None


@pytest.mark.qdrant
def test_real_qdrant_partial_write_retry(tmp_path, monkeypatch):
    knowledge = KnowledgeService(Settings(data_dir=tmp_path / "store"))
    client = QdrantClient(url=os.environ["ENGRAG_TEST_QDRANT_URL"], timeout=10, trust_env=False)
    prefix = "engrag_partial_" + uuid4().hex + "_"
    index = IndexService(knowledge, client, FakeEmbedding(), collection_prefix=prefix)
    kb = knowledge.create_knowledge_base("部分写入")["id"]
    seed(knowledge, kb, "真实Qdrant部分写入重试，" * 100)
    request = str(uuid4())
    original = QdrantVectorIndex.upsert
    invoked = False

    def partially_write(self, scope, points):
        nonlocal invoked
        if not invoked:
            invoked = True
            original(self, scope, points[: max(1, len(points) // 2)])
            raise OSError("injected after real partial write")
        return original(self, scope, points)

    collection = None
    try:
        monkeypatch.setattr(QdrantVectorIndex, "upsert", partially_write)
        with pytest.raises(APIError):
            index.build(kb, request)
        failed = index.get_build(kb, request)["generation"]
        collection = failed["collection_name"]
        with knowledge.db.sessions() as session:
            generation = session.get(IndexGeneration, failed["id"])
        count = index._index(generation).count(index._scope(generation))
        assert 0 < count < failed["expected_points"]
        assert current_id(index, kb) is None
        final = index.build(kb, request)
        assert final["state"] == "published"
        assert (
            index._index(generation).count(index._scope(generation))
            == final["generation"]["expected_points"]
        )
        assert index.build(kb, request)["attempts"] == 2
    finally:
        if collection:
            assert collection.startswith(prefix)
            assert client.delete_collection(collection)
        client.close()
        knowledge.close()
