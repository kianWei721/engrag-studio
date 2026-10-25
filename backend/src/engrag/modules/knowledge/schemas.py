"""HTTP 契约不暴露数据库实体或物理原文路径。"""

from uuid import UUID

from pydantic import BaseModel, Field


class KnowledgeBaseCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class KnowledgeBaseView(BaseModel):
    id: UUID
    name: str
    corpus_revision: int
    created_at: str


class DocumentView(BaseModel):
    id: UUID
    knowledge_base_id: UUID
    source_name: str
    current_revision_id: UUID | None
    created_at: str


class ChunkSetView(BaseModel):
    id: UUID
    revision_id: UUID
    splitter_fingerprint: str
    algorithm: str
    parameters: dict[str, str | int]
    chunk_count: int
    created_at: str


class RevisionView(BaseModel):
    id: UUID
    document_id: UUID
    content_sha256: str
    source_name: str
    byte_length: int
    char_length: int
    created_at: str
    chunk_sets: list[ChunkSetView]
    chunk_sets_total: int


class ImportResult(BaseModel):
    attempt_id: UUID
    document_id: UUID
    revision: RevisionView
    chunk_set: ChunkSetView
    revision_reused: bool
    head_changed: bool


class ChunkView(BaseModel):
    id: UUID
    revision_id: UUID
    chunk_set_id: UUID
    ordinal: int
    start_char: int
    end_char: int
    start_byte: int
    end_byte: int
    start_line: int
    end_line: int
    content_sha256: str
    text: str


class ChunkPage(BaseModel):
    items: list[ChunkView]
    total: int
    offset: int
    limit: int


class AttemptView(BaseModel):
    id: UUID
    state: str
    error_code: str | None
    artifact_state: str
    revision_id: UUID | None
    chunk_set_id: UUID | None
    created_at: str
    updated_at: str
