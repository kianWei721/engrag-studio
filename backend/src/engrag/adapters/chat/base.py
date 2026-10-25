"""聊天模型薄契约，供应商HTTP对象不进入业务层。"""

import json
from dataclasses import dataclass
from typing import Protocol


class ChatModelError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class ChatCompletion:
    payload: dict
    model_info: dict
    usage: dict[str, int | None]
    elapsed_ms: float


class ChatModel(Protocol):
    async def identity(self) -> dict: ...

    async def chat(self, messages: list[dict[str, str]], schema: dict) -> ChatCompletion: ...

    async def close(self) -> None: ...


def admission_bytes(messages: list[dict[str, str]], schema: dict, system_bytes: int = 0) -> int:
    # 准入估计用于资源保护，是否溢出最终由禁截断的服务端明确拒绝。
    return (
        sum(len(m["content"].encode()) for m in messages)
        + len(json.dumps(schema, separators=(",", ":")).encode())
        + 256
        + system_bytes
    )
