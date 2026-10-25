"""业务元数据模型；正文只存原文文件，分块保存来源范围。"""

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class KnowledgeBase(Base):
    __tablename__ = "knowledge_bases"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="知识库身份")
    name: Mapped[str] = mapped_column(String(120), comment="知识库名称")
    name_key: Mapped[str] = mapped_column(String(240), unique=True, comment="名称规范键")
    corpus_revision: Mapped[int] = mapped_column(Integer, default=0, comment="当前语料变更序号")
    created_at: Mapped[str] = mapped_column(String(40), comment="UTC 创建时间")


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("knowledge_base_id", "source_key", name="uq_document_source"),
        ForeignKeyConstraint(
            ["id", "current_revision_id"],
            ["document_revisions.document_id", "document_revisions.id"],
            name="fk_document_current_revision",
            deferrable=True,
            initially="DEFERRED",
        ),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="逻辑文档身份")
    knowledge_base_id: Mapped[str] = mapped_column(
        ForeignKey("knowledge_bases.id"), index=True, comment="所属知识库"
    )
    source_key: Mapped[str] = mapped_column(String(240), comment="文件名 NFC 及大小写折叠后的键")
    source_name: Mapped[str] = mapped_column(String(240), comment="首次导入的显示名称")
    current_revision_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True, comment="当前版本指针"
    )
    is_deleted: Mapped[int] = mapped_column(Integer, default=0, comment="文档失效标记，重传可恢复")
    created_at: Mapped[str] = mapped_column(String(40), comment="UTC 创建时间")


class DocumentRevision(Base):
    __tablename__ = "document_revisions"
    __table_args__ = (
        UniqueConstraint("document_id", "content_sha256", name="uq_revision_content"),
        UniqueConstraint("document_id", "id", name="uq_revision_owner"),
        CheckConstraint("byte_length > 0 AND char_length > 0", name="ck_revision_length"),
        CheckConstraint("length(content_sha256) = 64", name="ck_revision_hash"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="不可变内容版本身份")
    document_id: Mapped[str] = mapped_column(
        ForeignKey("documents.id"), index=True, comment="所属逻辑文档"
    )
    content_sha256: Mapped[str] = mapped_column(String(64), comment="原始 UTF-8 字节 SHA256")
    blob_key: Mapped[str] = mapped_column(String(37), unique=True, comment="服务生成的原文对象键")
    source_name: Mapped[str] = mapped_column(String(240), comment="版本接入时的显示名称")
    byte_length: Mapped[int] = mapped_column(Integer, comment="原始字节长度")
    char_length: Mapped[int] = mapped_column(Integer, comment="Unicode 码点数量")
    created_at: Mapped[str] = mapped_column(String(40), comment="UTC 创建时间")


class ChunkSet(Base):
    __tablename__ = "chunk_sets"
    __table_args__ = (
        UniqueConstraint("revision_id", "splitter_fingerprint", name="uq_chunkset_parameters"),
        UniqueConstraint("id", "revision_id", name="uq_chunkset_revision"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="不可变分块集合身份")
    revision_id: Mapped[str] = mapped_column(
        ForeignKey("document_revisions.id"), index=True, comment="所属原文版本"
    )
    splitter_fingerprint: Mapped[str] = mapped_column(
        String(64), comment="算法及参数规范 JSON 的 SHA256"
    )
    algorithm: Mapped[str] = mapped_column(String(80), comment="分块算法版本")
    parameters_json: Mapped[str] = mapped_column(String(512), comment="固定的分块参数 JSON")
    chunk_count: Mapped[int] = mapped_column(Integer, comment="块数量")
    created_at: Mapped[str] = mapped_column(String(40), comment="UTC 创建时间")


class Chunk(Base):
    __tablename__ = "chunks"
    __table_args__ = (
        UniqueConstraint("chunk_set_id", "ordinal", name="uq_chunk_ordinal"),
        ForeignKeyConstraint(
            ["chunk_set_id", "revision_id"],
            ["chunk_sets.id", "chunk_sets.revision_id"],
            name="fk_chunk_owned_revision",
        ),
        CheckConstraint(
            "start_char >= 0 AND end_char > start_char "
            "AND start_byte >= 0 AND end_byte > start_byte",
            name="ck_chunk_ranges",
        ),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="稳定的分块身份")
    chunk_set_id: Mapped[str] = mapped_column(String(36), index=True, comment="所属分块集合")
    revision_id: Mapped[str] = mapped_column(
        ForeignKey("document_revisions.id"), comment="关联不可变原文版本"
    )
    ordinal: Mapped[int] = mapped_column(Integer, comment="从零开始的序号")
    start_char: Mapped[int] = mapped_column(Integer, comment="起始 Unicode 码点位置，含")
    end_char: Mapped[int] = mapped_column(Integer, comment="结束 Unicode 码点位置，不含")
    start_byte: Mapped[int] = mapped_column(Integer, comment="起始 UTF-8 字节位置，含")
    end_byte: Mapped[int] = mapped_column(Integer, comment="结束 UTF-8 字节位置，不含")
    start_line: Mapped[int] = mapped_column(Integer, comment="一基起始行号")
    end_line: Mapped[int] = mapped_column(Integer, comment="一基结束行号")
    content_sha256: Mapped[str] = mapped_column(String(64), comment="原文切片的 SHA256")


class ImportAttempt(Base):
    __tablename__ = "import_attempts"
    __table_args__ = (
        CheckConstraint(
            "state IN ('processing','ready','failed','interrupted')", name="ck_attempt_state"
        ),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="导入尝试身份")
    knowledge_base_id: Mapped[str] = mapped_column(
        ForeignKey("knowledge_bases.id"), index=True, comment="目标知识库"
    )
    source_name: Mapped[str] = mapped_column(String(240), comment="已校验的文件名")
    content_sha256: Mapped[str] = mapped_column(String(64), comment="本次请求的原始字节哈希")
    planned_blob_key: Mapped[str] = mapped_column(String(37), comment="意图阶段预留的原文键")
    state: Mapped[str] = mapped_column(String(20), comment="处理状态")
    error_code: Mapped[str | None] = mapped_column(
        String(80), nullable=True, comment="安全的失败分类"
    )
    artifact_state: Mapped[str] = mapped_column(
        String(32), default="none", comment="原文补偿或保留状态"
    )
    revision_id: Mapped[str | None] = mapped_column(
        ForeignKey("document_revisions.id"), nullable=True, comment="成功的版本身份"
    )
    chunk_set_id: Mapped[str | None] = mapped_column(
        ForeignKey("chunk_sets.id"), nullable=True, comment="成功的分块集合"
    )
    revision_reused: Mapped[int] = mapped_column(Integer, default=0, comment="是否复用已有版本")
    head_changed: Mapped[int] = mapped_column(Integer, default=0, comment="是否改变当前头")
    created_at: Mapped[str] = mapped_column(String(40), comment="UTC 接纳时间")
    updated_at: Mapped[str] = mapped_column(String(40), comment="UTC 状态时间")
