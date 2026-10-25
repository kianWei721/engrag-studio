"""仅验证确定性契约；不会以真实模型身份报告或自动接替Ollama。"""

import json

from engrag.adapters.chat.base import ChatCompletion


class FakeChatModel:
    def __init__(self, responses: list[dict] | None = None):
        self.responses = list(responses or [])
        self.calls = []

    async def chat(self, messages: list[dict[str, str]], schema: dict) -> ChatCompletion:
        self.calls.append({"messages": messages, "schema": schema})
        payload = self.responses.pop(0) if self.responses else {"status": "insufficient_evidence"}
        return ChatCompletion(
            json.loads(json.dumps(payload)),
            await self.identity(),
            {"prompt_eval_count": None, "eval_count": None},
            0.0,
        )

    async def close(self) -> None:
        return None

    async def identity(self) -> dict:
        return {
            "provider": "fake",
            "is_mock": True,
            "name": "deterministic-scripted-v1",
            "digest": "fake:v1",
            "system_utf8_bytes": 0,
        }
