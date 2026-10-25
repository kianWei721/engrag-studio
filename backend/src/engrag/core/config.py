"""从进程环境读取配置，不隐式搜索项目外的配置文件。"""

import os
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import Field, HttpUrl, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[4]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="ENGRAG_", extra="ignore", hide_input_in_errors=True
    )

    qdrant_url: HttpUrl = HttpUrl("http://127.0.0.1:6333")
    qdrant_timeout_seconds: float = Field(default=2.0, gt=0, le=10, allow_inf_nan=False)
    access_token: SecretStr | None = None
    data_dir: Path = PROJECT_ROOT / "data"
    upload_timeout_seconds: float = Field(default=30.0, gt=0, le=120, allow_inf_nan=False)
    chunk_size: int = Field(default=400, ge=2, le=4096)
    chunk_overlap: int = Field(default=64, ge=0)
    embedding_enabled: bool = False
    blocked_document_ids: frozenset[UUID] = frozenset()
    llm_mode: Literal["disabled", "fake", "ollama"] = "disabled"
    ollama_url: HttpUrl = HttpUrl("http://127.0.0.1:11434")
    ollama_model: str = "qwen3:1.7b"
    ollama_model_digest: str | None = None
    llm_timeout_seconds: float = Field(default=90, gt=0, le=300, allow_inf_nan=False)
    llm_context_tokens: int = Field(default=4096, ge=2048, le=16384)
    llm_max_output_tokens: int = Field(default=512, ge=64, le=1024)
    llm_max_calls: int = Field(default=2, ge=1, le=2)
    rag_timeout_seconds: float = Field(default=180, gt=0, le=600, allow_inf_nan=False)

    @field_validator("ollama_url")
    @classmethod
    def validate_ollama_url(cls, value: HttpUrl) -> HttpUrl:
        if value.host not in {
            "127.0.0.1",
            "localhost",
            "host.docker.internal",
            "engrag-ollama",
        } or (
            value.username
            or value.password
            or value.query
            or value.fragment
            or value.path not in (None, "/")
        ):
            raise ValueError("本阶段只允许明确的本地Ollama根地址")
        return value

    @field_validator("ollama_model_digest")
    @classmethod
    def validate_model_digest(cls, value: str | None) -> str | None:
        if value is not None:
            value = value.removeprefix("sha256:").lower()
            if len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
                raise ValueError("模型摘要必须是64位SHA256")
        return value

    @field_validator("access_token")
    @classmethod
    def validate_access_token(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None:
            token = value.get_secret_value()
            if not 32 <= len(token) <= 512 or not all(33 <= ord(char) <= 126 for char in token):
                raise ValueError("访问令牌必须为 32 至 512 个可见 ASCII 字符且不含空白")
        return value

    @field_validator("data_dir")
    @classmethod
    def validate_data_dir(cls, value: Path) -> Path:
        # 这里只检查词法范围，文件系统层还会逐级拒绝符号链接。
        path = Path(os.path.abspath(PROJECT_ROOT / value))
        if path == PROJECT_ROOT or not path.is_relative_to(PROJECT_ROOT):
            raise ValueError("数据目录必须是当前项目的子目录")
        return path

    @model_validator(mode="after")
    def validate_chunk_parameters(self) -> "Settings":
        if self.chunk_overlap > self.chunk_size // 2:
            raise ValueError("分块重叠不能超过窗口的一半")
        return self

    @field_validator("qdrant_url")
    @classmethod
    def validate_qdrant_url(cls, value: HttpUrl) -> HttpUrl:
        # 当前仅允许配置服务根地址，避免凭据、查询参数或路径被意外带入探测。
        if value.username or value.password or value.query or value.fragment:
            raise ValueError("Qdrant 地址不能包含凭据、查询参数或片段")
        if value.path not in (None, "/"):
            raise ValueError("Qdrant 地址必须是服务根地址")
        return value
