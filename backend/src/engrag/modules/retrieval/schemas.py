"""面向调用方的不可变 Evidence，坐标语义与分数含义显式定义。"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from engrag.core.query import validate_query_text


class RetrievalInput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    query: str = Field(min_length=1, max_length=8192)
    top_k: int = Field(default=5, ge=1, le=100, strict=True)

    @field_validator("query")
    @classmethod
    def validate_text(cls, value: str) -> str:
        return validate_query_text(value)


class SourcePosition(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    start_char: int = Field(ge=0, description="零基Unicode码点，包含")
    end_char: int = Field(gt=0, description="零基Unicode码点，不包含")
    start_byte: int = Field(ge=0, description="零基UTF-8字节，包含")
    end_byte: int = Field(gt=0, description="零基UTF-8字节，不包含")
    start_line: int = Field(ge=1, description="一基行号，包含")
    end_line: int = Field(ge=1, description="一基行号，包含，CRLF计一次")

    @model_validator(mode="after")
    def valid_ranges(self):
        if (
            self.start_char >= self.end_char
            or self.start_byte >= self.end_byte
            or self.start_line > self.end_line
        ):
            raise ValueError("来源范围无效")
        return self


class Evidence(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    knowledge_base_id: UUID
    generation_id: UUID
    document_id: UUID
    revision_id: UUID
    chunk_set_id: UUID
    chunk_id: UUID
    title: str
    source_url: str
    position: SourcePosition
    text: str
    chunk_sha256: str = Field(pattern="^[0-9a-f]{64}$")
    source_sha256: str = Field(pattern="^[0-9a-f]{64}$")
    rank: int = Field(ge=1)
    raw_score: float = Field(allow_inf_nan=False)
    untrusted: Literal[True] = True


class QueryConfiguration(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    top_k: int
    embedding_fingerprint: str
    query_token_count: int
    max_query_tokens: int
    score_threshold: None = None
    score_semantics: Literal["cosine_similarity_not_probability"] = (
        "cosine_similarity_not_probability"
    )


class RetrievalResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    trace_id: str = Field(pattern="^[0-9a-f]{32}$")
    knowledge_base_id: UUID
    generation_id: UUID
    corpus_revision: int
    current_corpus_revision: int
    index_outdated: bool
    evidence_state: Literal["candidates", "no_evidence"]
    evidence: tuple[Evidence, ...]
    configuration: QueryConfiguration
    diagnostics_ms: dict[str, float]
