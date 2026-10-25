"""单构建执行者：快照先持久化、外部准备、完整核验、SQLite CAS 发布。"""

import hashlib
import json
import math
import re
import threading
import time
from array import array
from bisect import bisect_right
from dataclasses import asdict
from uuid import UUID, uuid4, uuid5

import httpx
from qdrant_client import QdrantClient
from qdrant_client.http.exceptions import ResponseHandlingException
from sqlalchemy import insert, select

from engrag.adapters.embedding.e5 import E5Embedding, Embedding, fingerprint, validate_vectors
from engrag.adapters.vector.qdrant import DensePoint, IndexScope, QdrantVectorIndex
from engrag.core.deadline import remaining_seconds
from engrag.core.errors import APIError
from engrag.core.query import validate_query_text
from engrag.modules.indexing.chunking import split_for_embedding
from engrag.modules.indexing.models import ActiveIndex, IndexBuild, IndexGeneration
from engrag.modules.knowledge.models import Chunk, ChunkSet, Document, DocumentRevision
from engrag.modules.knowledge.service import KnowledgeService, now


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


class IndexService:
    def __init__(
        self,
        knowledge: KnowledgeService,
        client: QdrantClient,
        embedding: Embedding | None = None,
        *,
        collection_prefix: str = "engrag_dense_",
    ):
        self.knowledge, self.client, self._embedding = knowledge, client, embedding
        self.collection_prefix = collection_prefix
        self.build_gate = threading.Lock()
        self.model_lock = threading.Lock()
        self.response_gate = knowledge.response_gate
        self.recover()

    @property
    def embedding(self) -> Embedding:
        if self._embedding is None:
            with self.model_lock:
                if self._embedding is None:
                    self._embedding = E5Embedding()
        return self._embedding

    def recover(self) -> None:
        with self.knowledge.write_lock, self.knowledge.db.sessions.begin() as session:
            for active in session.scalars(select(ActiveIndex)):
                generation = session.get(IndexGeneration, active.generation_id)
                if (
                    generation.state != "published"
                    or generation.knowledge_base_id != active.knowledge_base_id
                ):
                    raise RuntimeError("发布指针与索引状态矛盾，需要显式核对")
            for build in session.scalars(
                select(IndexBuild).where(IndexBuild.state.in_(["building", "ready"]))
            ):
                generation = session.get(IndexGeneration, build.generation_id)
                active = session.get(ActiveIndex, build.knowledge_base_id)
                if active and active.generation_id == generation.id:
                    raise RuntimeError("发布记录与构建状态矛盾")
                build.state, build.error_code, build.updated_at = (
                    "interrupted",
                    "PROCESS_INTERRUPTED",
                    now(),
                )
                generation.state, generation.updated_at = "interrupted", now()

    @staticmethod
    def _owned(session, model, kb_id: str, identity: str):
        value = session.get(model, identity)
        if value is None or value.knowledge_base_id != kb_id:
            raise APIError(404, "INDEX_NOT_FOUND", "索引记录不存在")
        return value

    def _index(self, generation: IndexGeneration) -> QdrantVectorIndex:
        return QdrantVectorIndex(self.client, generation.collection_name, generation.dimension)

    @staticmethod
    def _scope(generation: IndexGeneration) -> IndexScope:
        return IndexScope(UUID(generation.knowledge_base_id), UUID(generation.id))

    def get_build(self, kb_id: str, build_id: str) -> dict:
        with self.knowledge.db.sessions() as session:
            build = self._owned(session, IndexBuild, kb_id, build_id)
            generation = session.get(IndexGeneration, build.generation_id)
            return {
                "id": build.id,
                "state": build.state,
                "attempts": build.attempts,
                "error_code": build.error_code,
                "generation": self._view(generation),
            }

    @staticmethod
    def _view(generation: IndexGeneration) -> dict:
        return {
            key: getattr(generation, key)
            for key in (
                "id",
                "knowledge_base_id",
                "state",
                "corpus_revision",
                "base_generation_id",
                "fingerprint",
                "embedding_fingerprint",
                "collection_name",
                "dimension",
                "expected_points",
                "point_manifest_hash",
                "created_at",
                "updated_at",
            )
        } | {
            "embedding": json.loads(generation.embedding_json),
            "pipeline": json.loads(generation.pipeline_json),
            "members": json.loads(generation.snapshot_json),
        }

    def active(self, kb_id: str) -> dict:
        with self.knowledge.db.sessions() as session:
            kb = self.knowledge._kb(session, kb_id)
            active = session.get(ActiveIndex, kb_id)
            generation = session.get(IndexGeneration, active.generation_id) if active else None
            return {
                "current_corpus_revision": kb.corpus_revision,
                "index_outdated": generation is None
                or generation.corpus_revision != kb.corpus_revision,
                "generation": self._view(generation) if generation else None,
            }

    def _plan(self, kb_id: str, build_id: str) -> IndexGeneration:
        try:
            identity = self.embedding.identity
        except Exception:
            raise APIError(
                503, "EMBEDDING_UNAVAILABLE", "本地固定模型不可用，请先显式准备并核对文件"
            ) from None
        embedding_fp = fingerprint(identity)
        verified_active_id = self._reusable_active(kb_id)
        pipeline = {
            "algorithm": "token-budget-character-window-v1",
            "max_characters": self.knowledge.parameters.size,
            "overlap_characters": self.knowledge.parameters.overlap,
            "embedding_fingerprint": embedding_fp,
            "max_tokens": identity["max_tokens"],
        }
        with self.knowledge.write_lock, self.knowledge.db.sessions.begin() as session:
            kb = self.knowledge._kb(session, kb_id)
            existing = session.get(IndexBuild, build_id)
            if existing:
                if existing.knowledge_base_id != kb_id:
                    raise APIError(409, "IDEMPOTENCY_CONFLICT", "请求身份已在其他范围使用")
                return session.get(IndexGeneration, existing.generation_id)
            active = session.get(ActiveIndex, kb_id)
            snapshot = []
            set_fp = fingerprint(pipeline)
            for doc, revision in session.execute(
                select(Document, DocumentRevision)
                .join(DocumentRevision, Document.current_revision_id == DocumentRevision.id)
                .where(Document.knowledge_base_id == kb_id, Document.is_deleted == 0)
                .order_by(Document.id)
            ):
                snapshot.append(
                    {
                        "document_id": doc.id,
                        "revision_id": revision.id,
                        "content_sha256": revision.content_sha256,
                        "chunk_set_id": str(uuid5(UUID(revision.id), set_fp)),
                        "splitter_fingerprint": set_fp,
                    }
                )
            generation_fp = fingerprint(
                {
                    "corpus_revision": kb.corpus_revision,
                    "members": snapshot,
                    "pipeline": pipeline,
                    "embedding": identity,
                }
            )
            generation = session.get(IndexGeneration, active.generation_id) if active else None
            reused = bool(
                generation
                and generation.id == verified_active_id
                and generation.fingerprint == generation_fp
            )
            if not reused:
                generation = IndexGeneration(
                    id=str(uuid4()),
                    knowledge_base_id=kb_id,
                    state="building",
                    corpus_revision=kb.corpus_revision,
                    base_generation_id=active.generation_id if active else None,
                    fingerprint=generation_fp,
                    embedding_fingerprint=embedding_fp,
                    embedding_json=canonical(identity),
                    pipeline_json=canonical(pipeline),
                    snapshot_json=canonical(snapshot),
                    dimension=identity["dimension"],
                    collection_name=self.collection_prefix + embedding_fp,
                    expected_points=0,
                    created_at=now(),
                    updated_at=now(),
                )
                session.add(generation)
                session.flush()
            session.add(
                IndexBuild(
                    id=build_id,
                    knowledge_base_id=kb_id,
                    generation_id=generation.id,
                    state="published" if reused else "building",
                    attempts=0,
                    created_at=now(),
                    updated_at=now(),
                )
            )
            return generation

    def _source_chunks(self, generation: IndexGeneration, *, create: bool) -> list[dict]:
        pipeline = json.loads(generation.pipeline_json)
        result = []
        for member in json.loads(generation.snapshot_json):
            with self.knowledge.db.sessions() as session:
                revision = session.get(DocumentRevision, member["revision_id"])
                if (
                    revision is None
                    or revision.document_id != member["document_id"]
                    or revision.content_sha256 != member["content_sha256"]
                ):
                    raise ValueError("不可变原文版本与快照不一致")
                chunk_set = session.get(ChunkSet, member["chunk_set_id"])
            data = self.knowledge.storage.read_blob(
                revision.blob_key, revision.content_sha256, revision.byte_length
            )
            if (
                len(data) != revision.byte_length
                or hashlib.sha256(data).hexdigest() != revision.content_sha256
            ):
                raise ValueError("写入前原文长度或哈希核对失败")
            text = data.decode("utf-8")
            offsets = array("I", [0])
            for char in text:
                offsets.append(offsets[-1] + len(char.encode()))
            line_starts = [0, *(m.end() for m in re.finditer(r"\r\n|\r|\n", text))]
            if chunk_set is None and create:
                fragments = split_for_embedding(text, self.embedding, pipeline)
                with self.knowledge.write_lock, self.knowledge.db.sessions.begin() as session:
                    chunk_set = session.get(ChunkSet, member["chunk_set_id"])
                    if chunk_set is None:
                        chunk_set = ChunkSet(
                            id=member["chunk_set_id"],
                            revision_id=revision.id,
                            splitter_fingerprint=member["splitter_fingerprint"],
                            algorithm=pipeline["algorithm"],
                            parameters_json=canonical(pipeline),
                            chunk_count=len(fragments),
                            created_at=now(),
                        )
                        session.add(chunk_set)
                        session.flush()
                        session.execute(
                            insert(Chunk),
                            [
                                {
                                    "id": str(uuid5(UUID(chunk_set.id), str(f.ordinal))),
                                    "chunk_set_id": chunk_set.id,
                                    "revision_id": revision.id,
                                    **asdict(f),
                                }
                                for f in fragments
                            ],
                        )
            if (
                chunk_set is None
                or chunk_set.revision_id != revision.id
                or chunk_set.splitter_fingerprint != member["splitter_fingerprint"]
                or chunk_set.parameters_json != canonical(pipeline)
            ):
                raise ValueError("分块集合与固定快照不匹配")
            with self.knowledge.db.sessions() as session:
                chunks = list(
                    session.scalars(
                        select(Chunk)
                        .where(Chunk.chunk_set_id == chunk_set.id)
                        .order_by(Chunk.ordinal)
                    )
                )
            if len(chunks) != chunk_set.chunk_count:
                raise ValueError("分块集合数量不完整")
            for ordinal, chunk in enumerate(chunks):
                segment = data[chunk.start_byte : chunk.end_byte]
                if (
                    chunk.ordinal != ordinal
                    or chunk.revision_id != revision.id
                    or not 0 <= chunk.start_char < chunk.end_char <= len(text)
                    or chunk.start_byte != offsets[chunk.start_char]
                    or chunk.end_byte != offsets[chunk.end_char]
                    or chunk.start_line != bisect_right(line_starts, chunk.start_char)
                    or chunk.end_line != bisect_right(line_starts, chunk.end_char - 1)
                    or (
                        segment != text[chunk.start_char : chunk.end_char].encode()
                        or hashlib.sha256(segment).hexdigest() != chunk.content_sha256
                    )
                ):
                    raise ValueError("Chunk 原文坐标或哈希不匹配")
                result.append(
                    {
                        "id": chunk.id,
                        "text": segment.decode(),
                        "source_name": revision.source_name,
                        "source_sha256": revision.content_sha256,
                        "metadata": {
                            "document_id": member["document_id"],
                            "revision_id": revision.id,
                            "chunk_set_id": chunk_set.id,
                            "content_sha256": chunk.content_sha256,
                            "embedding_fingerprint": generation.embedding_fingerprint,
                            "start_char": chunk.start_char,
                            "end_char": chunk.end_char,
                            "start_byte": chunk.start_byte,
                            "end_byte": chunk.end_byte,
                            "start_line": chunk.start_line,
                            "end_line": chunk.end_line,
                        },
                    }
                )
                if len(result) > 8192:
                    raise ValueError("索引总分块数超过单机预览限制")
        return result

    @staticmethod
    def _expected(chunks: list[dict]) -> dict[str, dict]:
        return {c["id"]: c["metadata"] for c in chunks}

    def _verify_generation(self, generation: IndexGeneration) -> list[dict]:
        chunks = self._source_chunks(generation, create=False)
        expected = self._expected(chunks)
        if (
            len(chunks) != generation.expected_points
            or fingerprint(expected) != generation.point_manifest_hash
        ):
            raise ValueError("固定代来源或点清单不一致")
        self._index(generation).verify(self._scope(generation), expected)
        return chunks

    def _reusable_active(self, kb_id: str) -> str | None:
        with self.knowledge.db.sessions() as session:
            active = session.get(ActiveIndex, kb_id)
            generation = session.get(IndexGeneration, active.generation_id) if active else None
        if generation is not None and generation.state == "published":
            try:
                # 外部核验不处于 SQLite 事务内；损坏代不能被新请求伪装成完整结果。
                self._verify_generation(generation)
                return generation.id
            except Exception:
                return None
        return None

    def build(self, kb_id: str, build_id: str, *, publish: bool = True) -> dict:
        if not self.build_gate.acquire(blocking=False):
            raise APIError(409, "INDEX_BUILD_BUSY", "已有构建或回收正在执行")
        try:
            generation = self._plan(kb_id, build_id)
            if generation.state in {"published", "superseded"}:
                try:
                    self._verify_generation(generation)
                except Exception:
                    raise APIError(
                        503, "INDEX_REPLAY_UNAVAILABLE", "原请求的索引不可用，请用新请求身份重建"
                    ) from None
                return self.get_build(kb_id, build_id)
            if generation.state in {"stale", "gc_pending", "collected"}:
                raise APIError(409, "INDEX_NOT_RETRYABLE", "此代不可重试，请提交新的构建身份")
            if fingerprint(self.embedding.identity) != generation.embedding_fingerprint:
                raise APIError(409, "EMBEDDING_MISMATCH", "重试模型必须与原构建一致")
            self._start_attempt(kb_id, build_id, generation.id)
            chunks = self._source_chunks(generation, create=True)
            expected = self._expected(chunks)
            manifest_hash = fingerprint(expected)
            with self.knowledge.write_lock, self.knowledge.db.sessions.begin() as session:
                stored = session.get(IndexGeneration, generation.id)
                if stored.point_manifest_hash and stored.point_manifest_hash != manifest_hash:
                    raise ValueError("已有点清单不能改变")
                if stored.point_manifest_hash is None:
                    stored.expected_points, stored.point_manifest_hash = len(chunks), manifest_hash
            index, scope = self._index(generation), self._scope(generation)
            index.ensure_collection()
            for start in range(0, len(chunks), 32):
                batch = chunks[start : start + 32]
                vectors = validate_vectors(
                    self.embedding.encode([x["text"] for x in batch], "passage"),
                    len(batch),
                    generation.dimension,
                )
                index.upsert(
                    scope,
                    [
                        DensePoint(UUID(c["id"]), v, c["metadata"])
                        for c, v in zip(batch, vectors, strict=True)
                    ],
                )
            index.verify(scope, expected)
            with self.knowledge.write_lock, self.knowledge.db.sessions.begin() as session:
                stored = session.get(IndexGeneration, generation.id)
                stored.state, stored.updated_at = "ready", now()
                build = session.get(IndexBuild, build_id)
                build.state, build.updated_at = "ready", now()
            if publish:
                self._publish(kb_id, build_id)
            return self.get_build(kb_id, build_id)
        except APIError:
            raise
        except Exception:
            return self._failure(kb_id, build_id, "INDEX_BUILD_FAILED")
        finally:
            self.build_gate.release()

    def _start_attempt(self, kb_id: str, build_id: str, generation_id: str) -> None:
        stale = False
        with self.knowledge.write_lock, self.knowledge.db.sessions.begin() as session:
            generation = session.get(IndexGeneration, generation_id)
            active = session.get(ActiveIndex, kb_id)
            kb = self.knowledge._kb(session, kb_id)
            if (
                kb.corpus_revision != generation.corpus_revision
                or (active.generation_id if active else None) != generation.base_generation_id
            ):
                stale = True
            build = session.get(IndexBuild, build_id)
            build.state = generation.state = "stale" if stale else "building"
            build.error_code = "STALE_SNAPSHOT" if stale else None
            if not stale:
                build.attempts += 1
            build.updated_at = generation.updated_at = now()
        if stale:
            raise APIError(409, "STALE_SNAPSHOT", "语料或发布代已变更，请新建快照", build_id)

    def _failure(self, kb_id: str, build_id: str, code: str) -> dict:
        try:
            # 新连接先核对发布是否实际提交，禁止以 commit 报错推断失败。
            with self.knowledge.db.sessions() as session:
                build = self._owned(session, IndexBuild, kb_id, build_id)
                active = session.get(ActiveIndex, kb_id)
                if (
                    active
                    and active.generation_id == build.generation_id
                    and build.state == "published"
                ):
                    return self.get_build(kb_id, build_id)
                generation_id = build.generation_id
            with self.knowledge.write_lock, self.knowledge.db.sessions.begin() as session:
                build = session.get(IndexBuild, build_id)
                generation = session.get(IndexGeneration, generation_id)
                build.state, build.error_code, build.updated_at = "failed", code, now()
                if generation.state not in {
                    "published",
                    "superseded",
                    "stale",
                    "gc_pending",
                    "collected",
                }:
                    generation.state, generation.updated_at = "failed", now()
        except Exception:
            raise APIError(
                503, "INDEX_RESULT_UNCONFIRMED", "构建结果待恢复核对", build_id
            ) from None
        raise APIError(503, code, "构建未完成；旧发布代保持不变，可查询后显式重试", build_id)

    def publish(self, kb_id: str, build_id: str) -> dict:
        if not self.build_gate.acquire(blocking=False):
            raise APIError(409, "INDEX_BUILD_BUSY", "已有构建或回收正在执行")
        try:
            self._publish(kb_id, build_id)
            return self.get_build(kb_id, build_id)
        except APIError:
            raise
        except Exception:
            return self._failure(kb_id, build_id, "INDEX_PUBLISH_FAILED")
        finally:
            self.build_gate.release()

    def _publish(self, kb_id: str, build_id: str) -> None:
        with self.response_gate, self.knowledge.write_lock:
            with self.knowledge.db.sessions() as session:
                build = self._owned(session, IndexBuild, kb_id, build_id)
                generation = session.get(IndexGeneration, build.generation_id)
                if build.state == "published":
                    return
                if generation.state != "ready":
                    raise APIError(409, "INDEX_NOT_READY", "只能发布完整待发布代")
            chunks = self._source_chunks(generation, create=False)
            expected = self._expected(chunks)
            if (
                len(chunks) != generation.expected_points
                or fingerprint(expected) != generation.point_manifest_hash
            ):
                raise ValueError("发布清单不一致")
            self._index(generation).verify(self._scope(generation), expected)
            stale = False
            with self.knowledge.db.sessions.begin() as session:
                kb = self.knowledge._kb(session, kb_id)
                active = session.get(ActiveIndex, kb_id)
                stored = session.get(IndexGeneration, generation.id)
                build = session.get(IndexBuild, build_id)
                if (
                    kb.corpus_revision != generation.corpus_revision
                    or (active.generation_id if active else None) != generation.base_generation_id
                ):
                    stored.state, build.state, build.error_code = "stale", "stale", "STALE_SNAPSHOT"
                    stale = True
                else:
                    if active:
                        old = session.get(IndexGeneration, active.generation_id)
                        old.state, old.updated_at = "superseded", now()
                        active.generation_id = generation.id
                    else:
                        session.add(
                            ActiveIndex(knowledge_base_id=kb_id, generation_id=generation.id)
                        )
                    stored.state, build.state, build.error_code = "published", "published", None
                stored.updated_at, build.updated_at = now(), now()
            if stale:
                raise APIError(
                    409, "STALE_SNAPSHOT", "已拒绝过期快照，请提交新的构建身份", build_id
                )

    def invalidate(self, kb_id: str, document_id: str) -> dict:
        with (
            self.response_gate,
            self.knowledge.write_lock,
            self.knowledge.db.sessions.begin() as session,
        ):
            kb = self.knowledge._kb(session, kb_id)
            document = self._owned(session, Document, kb_id, document_id)
            self.knowledge.read_policy.require(document.id)
            if not document.is_deleted:
                document.is_deleted = 1
                kb.corpus_revision += 1
            return {
                "document_id": document.id,
                "invalidated": True,
                "corpus_revision": kb.corpus_revision,
            }

    def collect(self, kb_id: str, generation_id: str) -> dict:
        if not self.build_gate.acquire(blocking=False):
            raise APIError(409, "INDEX_BUILD_BUSY", "构建执行中不能回收")
        try:
            with self.response_gate, self.knowledge.write_lock:
                with self.knowledge.db.sessions.begin() as session:
                    generation = self._owned(session, IndexGeneration, kb_id, generation_id)
                    active = session.get(ActiveIndex, kb_id)
                    if (active and active.generation_id == generation.id) or generation.state in {
                        "building",
                        "ready",
                        "published",
                    }:
                        raise APIError(409, "GENERATION_IN_USE", "禁止回收当前或待发布代")
                    if generation.state == "collected":
                        return {"generation_id": generation.id, "state": "collected"}
                    generation.state, generation.updated_at = "gc_pending", now()
                self._index(generation).delete_scope(self._scope(generation))
                with self.knowledge.db.sessions.begin() as session:
                    stored = session.get(IndexGeneration, generation.id)
                    stored.state, stored.updated_at = "collected", now()
                return {"generation_id": generation.id, "state": "collected"}
        except APIError:
            raise
        except Exception:
            raise APIError(503, "INDEX_GC_UNCONFIRMED", "回收结果待核对，可显式重试") from None
        finally:
            self.build_gate.release()

    def search_locked(self, kb_id: str, query: str, limit: int = 5) -> dict:
        # 调用方持有响应 gate 至 ASGI 交付；本函数固定代并完整校验后一次性返回。
        started = time.perf_counter()
        timings: dict[str, float] = {}
        phase = "snapshot"
        try:
            validate_query_text(query)
            if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
                raise ValueError("Top-K必须是1至100的整数")
        except ValueError:
            raise APIError(422, "INVALID_QUERY", "查询文本或Top-K无效") from None
        try:
            with self.knowledge.write_lock:
                with self.knowledge.db.sessions() as session:
                    kb = self.knowledge._kb(session, kb_id)
                    active = session.get(ActiveIndex, kb_id)
                    if not active:
                        raise APIError(409, "NO_ACTIVE_INDEX", "知识库尚无发布索引")
                    generation = session.get(IndexGeneration, active.generation_id)
                    if generation is None or generation.state != "published":
                        raise APIError(503, "ACTIVE_INDEX_UNAVAILABLE", "发布代状态无效")
                    valid = {
                        value
                        for value in session.scalars(
                            select(Document.id).where(
                                Document.knowledge_base_id == kb_id, Document.is_deleted == 0
                            )
                        )
                        if self.knowledge.read_policy.can_read(value)
                    }
                    corpus_revision = kb.corpus_revision
                timings["snapshot_ms"] = (time.perf_counter() - started) * 1000
                phase = "embedding"
                stamp = time.perf_counter()
                model = self.embedding
                identity = model.identity
                if (
                    fingerprint(identity) != generation.embedding_fingerprint
                    or identity["dimension"] != generation.dimension
                ):
                    raise APIError(409, "EMBEDDING_MISMATCH", "当前模型不能查询此发布代")
                try:
                    token_count = model.token_count(query, "query")
                except ValueError:
                    raise APIError(422, "INVALID_QUERY", "查询无法被固定tokenizer编码") from None
                if token_count > identity["max_tokens"]:
                    raise APIError(422, "QUERY_TOO_LONG", "查询含前缀和特殊token超过模型上限")
                timings["query_validation_ms"] = (time.perf_counter() - stamp) * 1000
                phase = "source_integrity"
                stamp = time.perf_counter()
                chunks = self._source_chunks(generation, create=False)
                expected = self._expected(chunks)
                if (
                    len(chunks) != generation.expected_points
                    or fingerprint(expected) != generation.point_manifest_hash
                ):
                    raise ValueError("发布清单校验失败")
                timings["source_validation_ms"] = (time.perf_counter() - stamp) * 1000
                index, scope = self._index(generation), self._scope(generation)
                phase = "vector_integrity"
                stamp = time.perf_counter()
                index.verify(scope, expected)
                timings["vector_validation_ms"] = (time.perf_counter() - stamp) * 1000
                allowed = sorted(
                    valid.intersection(
                        m["document_id"] for m in json.loads(generation.snapshot_json)
                    )
                )
                phase = "embedding"
                stamp = time.perf_counter()
                query_vector = validate_vectors(
                    model.encode([query], "query"), 1, generation.dimension
                )[0]
                timings["encode_ms"] = (time.perf_counter() - stamp) * 1000
                phase = "qdrant_search"
                stamp = time.perf_counter()
                hits = (
                    index.search(scope, query_vector, limit=limit, document_ids=allowed)
                    if allowed
                    else []
                )
                timings["search_ms"] = (time.perf_counter() - stamp) * 1000
                phase = "evidence_integrity"
                stamp = time.perf_counter()
                eligible_count = sum(c["metadata"]["document_id"] in valid for c in chunks)
                if len(hits) != min(limit, eligible_count) or len(
                    {h.chunk_id for h in hits}
                ) != len(hits):
                    raise ValueError("检索结果缺失或重复，不允许部分成功")
                lookup = {c["id"]: c for c in chunks}
                result = []
                for hit in hits:
                    item = lookup.get(str(hit.chunk_id))
                    if (
                        not item
                        or item["metadata"] != hit.metadata
                        or hit.metadata["document_id"] not in valid
                        or not math.isfinite(hit.score)
                    ):
                        raise ValueError("候选证据不属于固定代或已失效")
                    self.knowledge.read_policy.require(hit.metadata["document_id"])
                    result.append(
                        {
                            "chunk_id": str(hit.chunk_id),
                            "score": hit.score,
                            "text": item["text"],
                            "source_name": item["source_name"],
                            "source_sha256": item["source_sha256"],
                            **hit.metadata,
                        }
                    )
                timings["evidence_validation_ms"] = (time.perf_counter() - stamp) * 1000
                timings["service_ms"] = (time.perf_counter() - started) * 1000
                return {
                    "generation_id": generation.id,
                    "corpus_revision": generation.corpus_revision,
                    "current_corpus_revision": corpus_revision,
                    "index_outdated": generation.corpus_revision != corpus_revision,
                    "hits": result,
                    "diagnostics": timings,
                    "embedding_fingerprint": generation.embedding_fingerprint,
                    "query_token_count": token_count,
                    "max_query_tokens": identity["max_tokens"],
                }
        except APIError:
            raise
        except (httpx.TimeoutException, ResponseHandlingException) as error:
            cause = error.source if isinstance(error, ResponseHandlingException) else error
            if isinstance(cause, httpx.TimeoutException):
                raise APIError(504, "RETRIEVAL_TIMEOUT", "检索依赖超时，未返回部分证据") from None
            raise APIError(503, "RETRIEVAL_UNAVAILABLE", "检索连接不可用，未返回部分证据") from None
        except Exception:
            code = (
                "QUERY_EMBEDDING_UNAVAILABLE"
                if phase == "embedding"
                else "RETRIEVAL_INTEGRITY_OR_DEPENDENCY_FAILED"
            )
            raise APIError(503, code, "检索依赖或证据校验失败，不回退或混用其他代") from None

    @staticmethod
    def _answer_stamp(generation: IndexGeneration) -> dict:
        # 发布状态与更新时间会变化；索引身份和全部不可变快照字段必须保持一致。
        names = (
            "knowledge_base_id",
            "id",
            "fingerprint",
            "corpus_revision",
            "embedding_fingerprint",
            "embedding_json",
            "pipeline_json",
            "snapshot_json",
            "dimension",
            "collection_name",
            "expected_points",
            "point_manifest_hash",
        )
        return {
            "generation_id": generation.id,
            "knowledge_base_id": generation.knowledge_base_id,
            "integrity_fingerprint": fingerprint(
                {name: getattr(generation, name) for name in names}
            ),
        }

    def capture_answer_stamp_locked(self, kb_id: str, generation_id: str) -> dict:
        with self.knowledge.db.sessions() as session:
            generation = self._owned(session, IndexGeneration, kb_id, generation_id)
            return self._answer_stamp(generation)

    def validate_answer_evidence_locked(
        self, kb_id: str, stamp: dict, selected: tuple, deadline: float
    ) -> None:
        # 调用方已持response_gate；模型生成期间不持锁，最终只复核捕获的原代。
        if not self.knowledge.write_lock.acquire(timeout=remaining_seconds(deadline)):
            raise APIError(504, "RAG_TIMEOUT", "问答来源锁等待超时")
        try:
            with self.knowledge.db.sessions() as session:
                generation = self._owned(session, IndexGeneration, kb_id, stamp["generation_id"])
                if generation.state not in {"published", "superseded"}:
                    raise APIError(409, "ANSWER_GENERATION_INVALIDATED", "问答使用的索引代已不可用")
                if self._answer_stamp(generation) != stamp:
                    raise ValueError("捕获的索引快照已被修改")
                for evidence in selected:
                    doc = session.get(Document, str(evidence.document_id))
                    if doc is None or doc.knowledge_base_id != kb_id or doc.is_deleted:
                        raise APIError(409, "ANSWER_EVIDENCE_INVALIDATED", "生成期间来源已失效")
                    self.knowledge.read_policy.require(doc.id)
            remaining_seconds(deadline)
            chunks = self._source_chunks(generation, create=False)
            expected = self._expected(chunks)
            if (
                len(chunks) != generation.expected_points
                or fingerprint(expected) != generation.point_manifest_hash
            ):
                raise ValueError("固定代来源清单不一致")
            remaining_seconds(deadline)
            self._index(generation).verify(self._scope(generation), expected)
            remaining_seconds(deadline)
            lookup = {item["id"]: item for item in chunks}
            for evidence in selected:
                item = lookup.get(str(evidence.chunk_id))
                if item is None:
                    raise ValueError("证据已不属于原快照")
                metadata = item["metadata"]
                trusted = {
                    "knowledge_base_id": kb_id,
                    "generation_id": generation.id,
                    "document_id": metadata["document_id"],
                    "revision_id": metadata["revision_id"],
                    "chunk_id": item["id"],
                    "chunk_set_id": metadata["chunk_set_id"],
                    "title": item["source_name"],
                    "text": item["text"],
                    "chunk_sha256": metadata["content_sha256"],
                    "source_sha256": item["source_sha256"],
                    "source_url": (
                        f"/api/v1/knowledge-bases/{kb_id}/revisions/{metadata['revision_id']}/source"
                    ),
                    "position": {
                        key: metadata[key]
                        for key in (
                            "start_char",
                            "end_char",
                            "start_byte",
                            "end_byte",
                            "start_line",
                            "end_line",
                        )
                    },
                }
                actual = evidence.model_dump(mode="json")
                if any(actual[key] != value for key, value in trusted.items()):
                    raise ValueError("证据与原文、坐标或固定索引代不一致")
            remaining_seconds(deadline)
        except APIError:
            raise
        except (httpx.TimeoutException, ResponseHandlingException) as error:
            cause = error.source if isinstance(error, ResponseHandlingException) else error
            if isinstance(cause, httpx.TimeoutException):
                raise APIError(
                    504, "ANSWER_VERIFICATION_TIMEOUT", "回答发布前依赖核验超时"
                ) from None
            raise APIError(503, "ANSWER_VERIFICATION_UNAVAILABLE", "回答发布前依赖不可用") from None
        except Exception:
            raise APIError(503, "ANSWER_EVIDENCE_CORRUPT", "回答发布前证据核验失败") from None
        finally:
            self.knowledge.write_lock.release()
