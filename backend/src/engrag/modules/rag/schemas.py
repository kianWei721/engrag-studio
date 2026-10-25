"""模型输出与对外来源契约分开；引文存在不代表事实已被证明。"""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from engrag.modules.retrieval.schemas import Evidence, RetrievalInput


class AnswerInput(RetrievalInput):
    pass


class ModelCitation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(pattern=r"^C[1-9][0-9]*$")
    quote: str = Field(min_length=1, max_length=256)


class ModelAnswer(BaseModel):
    """仅用于B05-C历史原件的V1评测；生产链路禁止使用。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    status: Literal["answered", "insufficient_evidence"]
    answer: str = Field(max_length=2048)
    citations: list[ModelCitation] = Field(max_length=5)

    @model_validator(mode="after")
    def consistent_status(self):
        if self.status == "answered" and (not self.answer.strip() or not self.citations):
            raise ValueError("有答案必须有非空回答与引用")
        if self.status == "insufficient_evidence" and (self.answer or self.citations):
            raise ValueError("证据不足不能携带事实答案或引用")
        return self


class GeneratedAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    status: Literal["answered"]
    answer: str = Field(min_length=1, max_length=2048, pattern=r"\S")
    citation_ids: list[Annotated[str, Field(pattern=r"^C[1-9][0-9]*$")]] = Field(
        min_length=1, max_length=5
    )


class GeneratedRefusal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    status: Literal["insufficient_evidence"]


ModelAnswerV2 = Annotated[GeneratedAnswer | GeneratedRefusal, Field(discriminator="status")]
_ANSWER_ADAPTER = TypeAdapter(ModelAnswerV2)


def parse_model_answer(payload: dict) -> GeneratedAnswer | GeneratedRefusal:
    # 只映射已经合法的分支，不删除非法字段，也不接受V1输出作为兼容回退。
    return _ANSWER_ADAPTER.validate_python(payload, strict=True)


def answer_schema() -> dict:
    # 去除对约束无作用的展示标题，减少结构化输出schema的上下文占用。
    def compact(value):
        if isinstance(value, dict):
            return {key: compact(item) for key, item in value.items() if key != "title"}
        if isinstance(value, list):
            return [compact(item) for item in value]
        return value

    # 此处只声明本地契约；Ollama分支Schema兼容性仍需单独授权验证。
    return compact(_ANSWER_ADAPTER.json_schema())


class AnswerCitation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    id: str
    quote: str
    evidence: Evidence


class AnswerResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    status: Literal["answered", "insufficient_evidence"]
    answer: str
    citations: tuple[AnswerCitation, ...]
    model_info: dict | None
    usage: dict[str, int | None]
    generation_id: UUID
    knowledge_base_id: UUID
    trace_id: str
    configuration: dict
    diagnostics_ms: dict[str, float]
    support_assessment: Literal["citation_and_exact_quote_only"] = "citation_and_exact_quote_only"
