"""同步构建和检索检查接口；没有问答生成或后台工作流。"""

import asyncio
import threading
import time
from collections.abc import Callable
from uuid import UUID

import anyio
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.responses import JSONResponse, Response

from engrag.core.deadline import remaining_seconds
from engrag.core.errors import APIError
from engrag.core.query import validate_query_text
from engrag.modules.knowledge.api import business_access


class BuildInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    publish: bool = True


class SearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=8192)
    limit: int = Field(default=5, ge=1, le=100, strict=True)

    @field_validator("query")
    @classmethod
    def validate_text(cls, value: str) -> str:
        return validate_query_text(value)


def service(request: Request):
    value = getattr(request.app.state, "index_service", None)
    if value is None:
        raise APIError(503, "INDEX_NOT_CONFIGURED", "索引服务尚未配置")
    return value


def model_service(request: Request):
    if not request.app.state.configuration.embedding_enabled:
        raise APIError(503, "EMBEDDING_NOT_ENABLED", "请准备固定本地模型并显式启用 Embedding")
    return service(request)


class EvidenceResponse(Response):
    media_type = "application/json"

    def __init__(
        self,
        index_service,
        kb_id: str,
        body: SearchInput,
        *,
        prepare_result: Callable[[float], dict] | None = None,
        deadline: float | None = None,
    ):
        super().__init__()
        self.index_service, self.kb_id, self.body_input = index_service, kb_id, body
        self.prepare_result = prepare_result
        self.deadline = deadline

    async def __call__(self, scope, receive, send):
        acquired = threading.Event()
        waiting = time.perf_counter()

        def prepare():
            # 同一次非放弃线程调用完成取锁和查询，避免等待者耗尽线程池导致持锁者饥饿。
            if self.deadline is None:
                self.index_service.response_gate.acquire()
            elif not self.index_service.response_gate.acquire(
                timeout=remaining_seconds(self.deadline)
            ):
                raise APIError(504, "RAG_TIMEOUT", "问答响应锁等待超时")
            acquired.set()
            if self.deadline is not None:
                remaining_seconds(self.deadline)
            if self.prepare_result is not None:
                result = self.prepare_result((time.perf_counter() - waiting) * 1000)
            else:
                result = self.index_service.search_locked(
                    self.kb_id, self.body_input.query, self.body_input.limit
                )
            if self.deadline is not None:
                remaining_seconds(self.deadline)
            return result

        preparation = asyncio.create_task(
            anyio.to_thread.run_sync(prepare, abandon_on_cancel=False)
        )
        try:
            data = await asyncio.shield(preparation)
            # 慢响应最多占用 gate 30 秒，边界仅为 ASGI 交付，不声称覆盖网络传输。
            timeout = 30 if self.deadline is None else min(30, remaining_seconds(self.deadline))
            async with asyncio.timeout(timeout):
                await JSONResponse(data, headers={"Cache-Control": "no-store"})(
                    scope, receive, send
                )
        finally:
            # 原生 Task.cancel 也不能放弃尚在取锁的工作线程，否则稍后取得的锁会泄漏。
            while not preparation.done():
                try:
                    await asyncio.shield(preparation)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if not preparation.cancelled():
                preparation.exception()
            if acquired.is_set():
                self.index_service.response_gate.release()


router = APIRouter(
    prefix="/api/v1/knowledge-bases/{kb_id}",
    tags=["index"],
    dependencies=[Depends(business_access)],
)


@router.post("/index-builds")
def build(kb_id: UUID, body: BuildInput, request: Request):
    return model_service(request).build(str(kb_id), str(body.request_id), publish=body.publish)


@router.get("/index-builds/{build_id}")
def get_build(kb_id: UUID, build_id: UUID, request: Request):
    return service(request).get_build(str(kb_id), str(build_id))


@router.post("/index-builds/{build_id}/retry")
def retry(kb_id: UUID, build_id: UUID, request: Request):
    index = model_service(request)
    index.get_build(str(kb_id), str(build_id))
    return index.build(str(kb_id), str(build_id))


@router.post("/index-builds/{build_id}/publish")
def publish(kb_id: UUID, build_id: UUID, request: Request):
    return model_service(request).publish(str(kb_id), str(build_id))


@router.get("/indexes/active")
def active(kb_id: UUID, request: Request):
    return service(request).active(str(kb_id))


@router.post("/indexes/search", response_class=JSONResponse)
def search(kb_id: UUID, body: SearchInput, request: Request):
    return EvidenceResponse(model_service(request), str(kb_id), body)


@router.delete("/documents/{document_id}")
def invalidate(kb_id: UUID, document_id: UUID, request: Request):
    return service(request).invalidate(str(kb_id), str(document_id))


@router.post("/index-generations/{generation_id}/collect")
def collect(kb_id: UUID, generation_id: UUID, request: Request):
    return service(request).collect(str(kb_id), str(generation_id))
