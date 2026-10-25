"""文档导入协议：持久意图、原文准备、元数据原子提交与结果核对。"""

import hashlib
import json
import threading
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from uuid import UUID, uuid4, uuid5

from sqlalchemy import func, insert, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from engrag.core.config import Settings
from engrag.core.document_access import DocumentReadPolicy
from engrag.core.errors import APIError
from engrag.modules.knowledge.chunking import (
    ChunkParameters,
    SourceChunk,
    decode_document,
    split_document,
    validate_filename,
)
from engrag.modules.knowledge.database import Database
from engrag.modules.knowledge.models import (
    Chunk,
    ChunkSet,
    Document,
    DocumentRevision,
    ImportAttempt,
    KnowledgeBase,
)
from engrag.modules.knowledge.storage import BlobReceipt, SafeStorage, StorageFailure


def now() -> str:
    return datetime.now(UTC).isoformat()


class KnowledgeService:
    def __init__(self, settings: Settings) -> None:
        self.write_lock = threading.RLock()
        self.response_gate = threading.Lock()
        self.parameters = ChunkParameters(settings.chunk_size, settings.chunk_overlap)
        self.read_policy = DocumentReadPolicy(
            frozenset(str(x) for x in settings.blocked_document_ids)
        )
        self.storage = SafeStorage(settings.data_dir)
        try:
            self.db = Database(self.storage)
        except BaseException:
            self.storage.close()
            raise
        try:
            self.db.migrate()
            self._recover_processing()
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        self.db.close()
        self.storage.close()

    @contextmanager
    def _read(self) -> Iterator[Session]:
        try:
            with self.db.sessions() as session:
                yield session
        except (SQLAlchemyError, StorageFailure, OSError):
            raise APIError(503, "DATABASE_UNAVAILABLE", "业务数据暂不可用") from None

    @staticmethod
    def _kb(session: Session, kb_id: str) -> KnowledgeBase:
        value = session.get(KnowledgeBase, kb_id)
        if value is None:
            raise APIError(404, "KNOWLEDGE_BASE_NOT_FOUND", "知识库不存在")
        return value

    @staticmethod
    def _kb_view(value: KnowledgeBase) -> dict:
        return {key: getattr(value, key) for key in ("id", "name", "corpus_revision", "created_at")}

    def create_knowledge_base(self, name: str) -> dict:
        name = unicodedata.normalize("NFC", name.strip())
        if not 1 <= len(name) <= 120 or not name.isprintable():
            raise APIError(422, "INVALID_NAME", "知识库名称无效")
        try:
            with self.write_lock, self.db.sessions.begin() as session:
                if session.scalar(
                    select(KnowledgeBase).where(KnowledgeBase.name_key == name.casefold())
                ):
                    raise APIError(409, "KNOWLEDGE_BASE_EXISTS", "同名知识库已存在")
                value = KnowledgeBase(
                    id=str(uuid4()),
                    name=name,
                    name_key=name.casefold(),
                    corpus_revision=0,
                    created_at=now(),
                )
                session.add(value)
                session.flush()
                result = self._kb_view(value)
            return result
        except SQLAlchemyError:
            raise APIError(
                503, "DATABASE_WRITE_FAILED", "知识库保存结果未确认，请查询后再重试"
            ) from None

    def list_knowledge_bases(self, offset: int = 0, limit: int = 200) -> list[dict]:
        with self._read() as session:
            return [
                self._kb_view(value)
                for value in session.scalars(
                    select(KnowledgeBase).order_by(KnowledgeBase.id).offset(offset).limit(limit)
                )
            ]

    def get_knowledge_base(self, kb_id: str) -> dict:
        with self._read() as session:
            return self._kb_view(self._kb(session, kb_id))

    def list_documents(self, kb_id: str, offset: int = 0, limit: int = 200) -> list[dict]:
        with self._read() as session:
            self._kb(session, kb_id)
            return [
                {
                    key: getattr(value, key)
                    for key in (
                        "id",
                        "knowledge_base_id",
                        "source_name",
                        "current_revision_id",
                        "created_at",
                    )
                }
                for value in session.scalars(
                    select(Document)
                    .where(
                        Document.knowledge_base_id == kb_id,
                        Document.id.not_in(self.read_policy.blocked_ids),
                    )
                    .order_by(Document.id)
                    .offset(offset)
                    .limit(limit)
                )
            ]

    def _revision(self, session: Session, kb_id: str, revision_id: str) -> DocumentRevision:
        value = session.scalar(
            select(DocumentRevision)
            .join(Document, DocumentRevision.document_id == Document.id)
            .where(
                DocumentRevision.id == revision_id,
                Document.knowledge_base_id == kb_id,
            )
        )
        if value is None:
            raise APIError(404, "REVISION_NOT_FOUND", "文档版本不存在")
        self.read_policy.require(value.document_id)
        if session.get(Document, value.document_id).is_deleted:
            raise APIError(410, "DOCUMENT_INVALIDATED", "文档已失效")
        return value

    @staticmethod
    def _chunk_set_view(value: ChunkSet) -> dict:
        return {
            **{
                key: getattr(value, key)
                for key in (
                    "id",
                    "revision_id",
                    "splitter_fingerprint",
                    "algorithm",
                    "chunk_count",
                    "created_at",
                )
            },
            "parameters": json.loads(value.parameters_json),
        }

    def _revision_view(self, session: Session, value: DocumentRevision) -> dict:
        result = {
            key: getattr(value, key)
            for key in (
                "id",
                "document_id",
                "content_sha256",
                "source_name",
                "byte_length",
                "char_length",
                "created_at",
            )
        }
        result["chunk_sets_total"] = session.scalar(
            select(func.count()).select_from(ChunkSet).where(ChunkSet.revision_id == value.id)
        )
        result["chunk_sets"] = [
            self._chunk_set_view(item)
            for item in session.scalars(
                select(ChunkSet)
                .where(ChunkSet.revision_id == value.id)
                .order_by(ChunkSet.id)
                .limit(100)
            )
        ]
        return result

    def get_revision(self, kb_id: str, revision_id: str) -> dict:
        with self._read() as session:
            return self._revision_view(session, self._revision(session, kb_id, revision_id))

    def list_revisions(
        self, kb_id: str, document_id: str, offset: int = 0, limit: int = 200
    ) -> list[dict]:
        with self._read() as session:
            document = session.scalar(
                select(Document).where(
                    Document.id == document_id, Document.knowledge_base_id == kb_id
                )
            )
            if document is None:
                raise APIError(404, "DOCUMENT_NOT_FOUND", "文档不存在")
            self.read_policy.require(document.id)
            return [
                self._revision_view(session, value)
                for value in session.scalars(
                    select(DocumentRevision)
                    .where(DocumentRevision.document_id == document_id)
                    .order_by(DocumentRevision.created_at, DocumentRevision.id)
                    .offset(offset)
                    .limit(limit)
                )
            ]

    def list_chunk_sets(self, kb_id: str, revision_id: str, offset: int, limit: int) -> list[dict]:
        with self._read() as session:
            self._revision(session, kb_id, revision_id)
            return [
                self._chunk_set_view(value)
                for value in session.scalars(
                    select(ChunkSet)
                    .where(ChunkSet.revision_id == revision_id)
                    .order_by(ChunkSet.id)
                    .offset(offset)
                    .limit(limit)
                )
            ]

    def source(self, kb_id: str, revision_id: str) -> bytes:
        with self._read() as session:
            value = self._revision(session, kb_id, revision_id)
            key, digest, length = value.blob_key, value.content_sha256, value.byte_length
        try:
            return self.storage.read_blob(key, digest, length)
        except (StorageFailure, OSError):
            raise APIError(503, "SOURCE_UNAVAILABLE", "原文缺失或完整性校验失败") from None

    def chunks(
        self, kb_id: str, revision_id: str, chunk_set_id: str, offset: int, limit: int
    ) -> dict:
        data = self.source(kb_id, revision_id)
        with self._read() as session:
            chunk_set = session.scalar(
                select(ChunkSet).where(
                    ChunkSet.id == chunk_set_id, ChunkSet.revision_id == revision_id
                )
            )
            if chunk_set is None:
                raise APIError(404, "CHUNK_SET_NOT_FOUND", "分块集合不存在")
            result = []
            for chunk in session.scalars(
                select(Chunk)
                .where(Chunk.chunk_set_id == chunk_set_id, Chunk.revision_id == revision_id)
                .order_by(Chunk.ordinal)
                .offset(offset)
                .limit(limit)
            ):
                segment = data[chunk.start_byte : chunk.end_byte]
                if hashlib.sha256(segment).hexdigest() != chunk.content_sha256:
                    raise APIError(503, "CHUNK_INTEGRITY_FAILED", "分块来源校验失败")
                result.append(
                    {
                        **{
                            key: getattr(chunk, key)
                            for key in (
                                "id",
                                "revision_id",
                                "chunk_set_id",
                                "ordinal",
                                "start_char",
                                "end_char",
                                "start_byte",
                                "end_byte",
                                "start_line",
                                "end_line",
                                "content_sha256",
                            )
                        },
                        "text": segment.decode("utf-8"),
                    }
                )
            return {
                "items": result,
                "total": chunk_set.chunk_count,
                "offset": offset,
                "limit": limit,
            }

    def get_attempt(self, kb_id: str, attempt_id: str) -> dict:
        with self._read() as session:
            value = session.scalar(
                select(ImportAttempt).where(
                    ImportAttempt.id == attempt_id, ImportAttempt.knowledge_base_id == kb_id
                )
            )
            if value is None:
                raise APIError(404, "ATTEMPT_NOT_FOUND", "导入记录不存在")
            return {
                key: getattr(value, key)
                for key in (
                    "id",
                    "state",
                    "error_code",
                    "artifact_state",
                    "revision_id",
                    "chunk_set_id",
                    "created_at",
                    "updated_at",
                )
            }

    def _result(self, session: Session, attempt: ImportAttempt) -> dict:
        revision = self._revision(session, attempt.knowledge_base_id, attempt.revision_id)
        chunk_set = session.get(ChunkSet, attempt.chunk_set_id)
        return {
            "attempt_id": attempt.id,
            "document_id": revision.document_id,
            "revision": self._revision_view(session, revision),
            "chunk_set": self._chunk_set_view(chunk_set),
            "revision_reused": bool(attempt.revision_reused),
            "head_changed": bool(attempt.head_changed),
        }

    def ingest(self, kb_id: str, filename: str, data: bytes) -> dict:
        name, source_key = validate_filename(filename)
        text_value = decode_document(data)
        fragments = split_document(text_value, self.parameters)
        digest = hashlib.sha256(data).hexdigest()
        attempt_id = str(uuid4())
        blob_key = f"{UUID(attempt_id).hex}.blob"
        receipt = None
        with self.response_gate, self.write_lock:
            # 意图先持久化；DB 完全不可用时不开始写原文。
            try:
                with self.db.sessions.begin() as session:
                    self._kb(session, kb_id)
                    existing_document = session.scalar(
                        select(Document.id).where(
                            Document.knowledge_base_id == kb_id, Document.source_key == source_key
                        )
                    )
                    if existing_document:
                        self.read_policy.require(existing_document)
                    session.add(
                        ImportAttempt(
                            id=attempt_id,
                            knowledge_base_id=kb_id,
                            source_name=name,
                            content_sha256=digest,
                            planned_blob_key=blob_key,
                            state="processing",
                            artifact_state="none",
                            created_at=now(),
                            updated_at=now(),
                        )
                    )
            except SQLAlchemyError:
                raise APIError(
                    503, "INTENT_UNCONFIRMED", "导入意图未确认，未开始保存原文", attempt_id
                ) from None
            try:
                with self._read() as session:
                    document = session.scalar(
                        select(Document).where(
                            Document.knowledge_base_id == kb_id, Document.source_key == source_key
                        )
                    )
                    document_id = document.id if document else str(uuid4())
                    existing = session.scalar(
                        select(DocumentRevision).where(
                            DocumentRevision.document_id == document_id,
                            DocumentRevision.content_sha256 == digest,
                        )
                    )
                    revision_id = existing.id if existing else str(uuid5(UUID(document_id), digest))
                    existing_blob_key = existing.blob_key if existing else None
                    current_bytes = session.scalar(
                        select(func.coalesce(func.sum(DocumentRevision.byte_length), 0))
                        .join(Document, Document.current_revision_id == DocumentRevision.id)
                        .where(Document.knowledge_base_id == kb_id)
                    )
                    old = (
                        session.get(DocumentRevision, document.current_revision_id)
                        if document and document.current_revision_id
                        else None
                    )
                    if (
                        current_bytes - (old.byte_length if old else 0) + len(data)
                        > 5 * 1024 * 1024
                    ):
                        raise APIError(
                            413, "KNOWLEDGE_BASE_FULL", "知识库当前文档总量不能超过 5 MiB"
                        )
                if existing_blob_key is not None:
                    try:
                        self.storage.read_blob(existing_blob_key, digest, len(data))
                    except (StorageFailure, OSError):
                        raise APIError(503, "SOURCE_UNAVAILABLE", "已有版本的原文不可用") from None
                if existing is None:
                    receipt = self.storage.write_blob(blob_key, data)
                self._commit_upload(
                    kb_id,
                    source_key,
                    name,
                    data,
                    text_value,
                    digest,
                    document_id,
                    revision_id,
                    blob_key,
                    attempt_id,
                    fragments,
                )
                with self._read() as session:
                    return self._result(session, session.get(ImportAttempt, attempt_id))
            except APIError as error:
                return self._resolve_failure(attempt_id, receipt, error.code, error.status)
            except (StorageFailure, OSError):
                return self._resolve_failure(attempt_id, receipt, "STORAGE_WRITE_FAILED", 503)
            except SQLAlchemyError:
                return self._resolve_failure(attempt_id, receipt, "DATABASE_WRITE_FAILED", 503)
            except Exception:
                return self._resolve_failure(attempt_id, receipt, "IMPORT_FAILED", 500)

    def _commit_upload(
        self,
        kb_id: str,
        source_key: str,
        name: str,
        data: bytes,
        text_value: str,
        digest: str,
        document_id: str,
        revision_id: str,
        blob_key: str,
        attempt_id: str,
        fragments: list[SourceChunk],
    ) -> None:
        with self.db.sessions.begin() as session:
            kb = self._kb(session, kb_id)
            document = session.get(Document, document_id)
            if document is None:
                document = Document(
                    id=document_id,
                    knowledge_base_id=kb_id,
                    source_key=source_key,
                    source_name=name,
                    created_at=now(),
                )
                session.add(document)
                session.flush()
            revision = session.get(DocumentRevision, revision_id)
            reused = revision is not None
            if revision is None:
                revision = DocumentRevision(
                    id=revision_id,
                    document_id=document_id,
                    content_sha256=digest,
                    blob_key=blob_key,
                    source_name=name,
                    byte_length=len(data),
                    char_length=len(text_value),
                    created_at=now(),
                )
                session.add(revision)
                session.flush()
            set_id = str(uuid5(UUID(revision_id), self.parameters.fingerprint))
            chunk_set = session.get(ChunkSet, set_id)
            if chunk_set is None:
                chunk_set = ChunkSet(
                    id=set_id,
                    revision_id=revision_id,
                    splitter_fingerprint=self.parameters.fingerprint,
                    algorithm=self.parameters.version,
                    parameters_json=json.dumps(
                        self.parameters.as_dict(), sort_keys=True, separators=(",", ":")
                    ),
                    chunk_count=len(fragments),
                    created_at=now(),
                )
                session.add(chunk_set)
                session.flush()
                session.execute(
                    insert(Chunk),
                    [
                        {
                            "id": str(uuid5(UUID(set_id), str(fragment.ordinal))),
                            "chunk_set_id": set_id,
                            "revision_id": revision_id,
                            **asdict(fragment),
                        }
                        for fragment in fragments
                    ],
                )
            changed = document.current_revision_id != revision_id or bool(document.is_deleted)
            if changed:
                document.current_revision_id = revision_id
                document.is_deleted = 0
                kb.corpus_revision += 1
            attempt = session.get(ImportAttempt, attempt_id)
            attempt.state, attempt.artifact_state = "ready", "referenced"
            attempt.revision_id, attempt.chunk_set_id = revision_id, set_id
            attempt.revision_reused, attempt.head_changed = int(reused), int(changed)
            attempt.updated_at = now()

    def _resolve_failure(
        self, attempt_id: str, receipt: BlobReceipt | None, code: str, status: int
    ) -> dict:
        try:
            # 使用 NullPool 的独立新连接核对提交结果；不能把 commit 报错当作回滚证明。
            with self.db.sessions() as session:
                attempt = session.get(ImportAttempt, attempt_id)
                if attempt is None:
                    raise RuntimeError("处理意图不可核对")
                if attempt.state == "ready":
                    return self._result(session, attempt)
                referenced = session.scalar(
                    select(DocumentRevision.id).where(
                        DocumentRevision.blob_key == attempt.planned_blob_key
                    )
                )
                if referenced:
                    raise RuntimeError("原文可能已提交，不能补偿删除")
                key = attempt.planned_blob_key
        except Exception:
            raise APIError(
                503,
                "IMPORT_RESULT_UNCONFIRMED",
                "导入结果未确认，保留处理意图供恢复核对",
                attempt_id,
            ) from None
        if receipt is not None:
            try:
                self.storage.discard_owned(receipt)
            except (StorageFailure, OSError):
                pass
        artifact_state = self.storage.blob_state(key)
        try:
            with self.db.sessions.begin() as session:
                attempt = session.get(ImportAttempt, attempt_id)
                attempt.state, attempt.error_code = "failed", code
                attempt.artifact_state, attempt.updated_at = artifact_state, now()
        except Exception:
            raise APIError(
                503, "IMPORT_RESULT_UNCONFIRMED", "导入失败状态待恢复核对", attempt_id
            ) from None
        raise APIError(status, code, "导入未完成，可使用导入身份查询状态", attempt_id)

    def _recover_processing(self) -> None:
        # SafeStorage 已持有独占进程锁，恢复不会误伤仍在工作的另一个实例。
        with self.db.sessions.begin() as session:
            for attempt in session.scalars(
                select(ImportAttempt).where(ImportAttempt.state == "processing")
            ):
                if session.scalar(
                    select(DocumentRevision.id).where(
                        DocumentRevision.blob_key == attempt.planned_blob_key
                    )
                ):
                    raise RuntimeError("处理记录与已提交版本不一致，需要人工核对")
                attempt.state, attempt.error_code = "interrupted", "PROCESS_INTERRUPTED"
                attempt.artifact_state = self.storage.blob_state(attempt.planned_blob_key)
                attempt.updated_at = now()
