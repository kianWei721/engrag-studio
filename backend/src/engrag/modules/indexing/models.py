"""索引身份与可变执行状态分开；不重复保存文档正文。"""

from sqlalchemy import ForeignKey, ForeignKeyConstraint, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from engrag.modules.knowledge.models import Base


class IndexGeneration(Base):
    __tablename__ = "index_generations"
    __table_args__ = (UniqueConstraint("knowledge_base_id", "id", name="uq_generation_owner"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="索引代身份")
    knowledge_base_id: Mapped[str] = mapped_column(
        ForeignKey("knowledge_bases.id"), index=True, comment="知识库"
    )
    state: Mapped[str] = mapped_column(String(20), comment="构建、发布、替换或回收状态")
    corpus_revision: Mapped[int] = mapped_column(Integer, comment="捕获的语料序号")
    base_generation_id: Mapped[str | None] = mapped_column(
        ForeignKey("index_generations.id"), nullable=True, comment="捕获的发布代"
    )
    fingerprint: Mapped[str] = mapped_column(String(64), index=True, comment="语料及处理配置指纹")
    embedding_fingerprint: Mapped[str] = mapped_column(String(64), comment="编码身份指纹")
    embedding_json: Mapped[str] = mapped_column(Text, comment="完整固定编码身份")
    pipeline_json: Mapped[str] = mapped_column(Text, comment="token 分块固定配置")
    snapshot_json: Mapped[str] = mapped_column(Text, comment="有序原文版本和分块集合清单")
    collection_name: Mapped[str] = mapped_column(String(100), comment="固定向量集合")
    dimension: Mapped[int] = mapped_column(Integer, comment="向量维度")
    expected_points: Mapped[int] = mapped_column(Integer, default=0, comment="预期点数")
    point_manifest_hash: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="点身份与来源清单哈希"
    )
    created_at: Mapped[str] = mapped_column(String(40), comment="UTC 创建时间")
    updated_at: Mapped[str] = mapped_column(String(40), comment="UTC 状态时间")


class IndexBuild(Base):
    __tablename__ = "index_builds"
    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, comment="调用方提供的幂等请求身份"
    )
    knowledge_base_id: Mapped[str] = mapped_column(
        ForeignKey("knowledge_bases.id"), index=True, comment="所属知识库"
    )
    generation_id: Mapped[str] = mapped_column(
        ForeignKey("index_generations.id"), comment="唯一构建目标"
    )
    state: Mapped[str] = mapped_column(String(20), comment="构建尝试状态")
    attempts: Mapped[int] = mapped_column(Integer, default=0, comment="显式执行次数")
    error_code: Mapped[str | None] = mapped_column(
        String(80), nullable=True, comment="安全错误分类"
    )
    created_at: Mapped[str] = mapped_column(String(40), comment="UTC 接纳时间")
    updated_at: Mapped[str] = mapped_column(String(40), comment="UTC 状态时间")


class ActiveIndex(Base):
    __tablename__ = "active_indexes"
    __table_args__ = (
        ForeignKeyConstraint(
            ["knowledge_base_id", "generation_id"],
            ["index_generations.knowledge_base_id", "index_generations.id"],
            name="fk_active_owner",
        ),
    )
    knowledge_base_id: Mapped[str] = mapped_column(
        ForeignKey("knowledge_bases.id"), primary_key=True, comment="知识库发布指针"
    )
    generation_id: Mapped[str] = mapped_column(String(36), unique=True, comment="已发布索引代")
