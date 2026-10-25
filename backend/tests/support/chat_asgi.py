"""仅供测试的聊天入口：复用正式应用认证，不运行数据库或索引生命周期。"""

from fastapi import FastAPI, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from engrag.adapters.chat.base import ChatCompletion, ChatModel, ChatModelError
from engrag.core.config import Settings
from engrag.core.errors import APIError
from engrag.main import create_app

CHAT_TEST_PATH = "/api/v1/_test/chat"


class ProbeInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    prompt: str = Field(min_length=1, max_length=512)


class ProbeOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    code: str
    ready: bool


class CountingModel:
    """透明统计调用次数，不模拟结果，也不提供失败回退。"""

    def __init__(self, model: ChatModel) -> None:
        self.model = model
        self.chat_calls = 0
        self.identity_calls = 0
        self.close_calls = 0

    async def identity(self) -> dict:
        self.identity_calls += 1
        return await self.model.identity()

    async def chat(self, messages: list[dict[str, str]], schema: dict) -> ChatCompletion:
        self.chat_calls += 1
        return await self.model.chat(messages, schema)

    async def close(self) -> None:
        self.close_calls += 1
        await self.model.close()


def create_chat_test_app(settings: Settings, model: ChatModel) -> FastAPI:
    """附加内存内测试路由；生产应用不会导入此文件或注册此路由。"""
    app = create_app(settings)
    app.state.chat_route_calls = 0

    @app.post(CHAT_TEST_PATH, include_in_schema=False)
    async def chat_probe(body: ProbeInput, request: Request) -> dict:
        app.state.chat_route_calls += 1
        try:
            completion = await model.chat(
                [
                    {
                        "role": "system",
                        "content": (
                            "Return JSON only. Fact: the code is ASGI-17. Set ready to true."
                        ),
                    },
                    {"role": "user", "content": body.prompt},
                ],
                ProbeOutput.model_json_schema(),
            )
        except ChatModelError as error:
            status = {"OLLAMA_TIMEOUT": 504, "OLLAMA_UNAVAILABLE": 503}.get(error.code, 502)
            raise APIError(status, error.code, "模型调用失败") from None
        try:
            output = ProbeOutput.model_validate(completion.payload)
        except ValidationError:
            # Schema属于调用方契约；适配器的JSON合法性不能替代严格字段校验。
            raise APIError(502, "MODEL_SCHEMA_INVALID", "模型输出结构无效") from None
        return {
            "payload": output.model_dump(),
            "model_info": completion.model_info,
            "usage": completion.usage,
            "adapter_elapsed_ms": completion.elapsed_ms,
            "trace_id": request.state.request_id,
        }

    return app
