"""应用工厂：公开健康检查、统一认证与文档接入。"""

from contextlib import asynccontextmanager
from typing import Literal

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from engrag.core.config import Settings
from engrag.core.errors import APIError
from engrag.core.health import QdrantProbe
from engrag.core.security import BusinessGuard
from engrag.modules.indexing.api import router as index_router
from engrag.modules.knowledge.api import router
from engrag.modules.rag.api import router as rag_router
from engrag.modules.retrieval.api import router as retrieval_router


class LivenessResponse(BaseModel):
    status: Literal["alive"] = "alive"


class DependencyStatus(BaseModel):
    qdrant: Literal["up", "down"]


class ReadinessResponse(BaseModel):
    status: Literal["ready", "unready"]
    components: DependencyStatus


def create_app(settings: Settings | None = None) -> FastAPI:
    configuration = settings if settings is not None else Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        knowledge_service = None
        vector_client = None
        chat_model = None
        app.state.chat_model = None
        app.state.knowledge_service = None
        app.state.index_service = None
        app.state.configuration = configuration
        try:
            if configuration.access_token is not None:
                from engrag.modules.knowledge.service import KnowledgeService

                knowledge_service = await run_in_threadpool(KnowledgeService, configuration)
                app.state.knowledge_service = knowledge_service
                from qdrant_client import QdrantClient

                from engrag.modules.indexing.service import IndexService

                vector_client = QdrantClient(
                    url=str(configuration.qdrant_url),
                    timeout=configuration.qdrant_timeout_seconds,
                    trust_env=False,
                    check_compatibility=False,
                )
                app.state.index_service = await run_in_threadpool(
                    IndexService, knowledge_service, vector_client
                )
                if configuration.llm_mode == "ollama":
                    if not configuration.ollama_model_digest:
                        raise RuntimeError("真实聊天模型必须固定模型摘要")
                    from engrag.adapters.chat.ollama import OllamaChatModel

                    chat_model = OllamaChatModel(configuration)
                elif configuration.llm_mode == "fake":
                    from engrag.adapters.chat.fake import FakeChatModel

                    chat_model = FakeChatModel()
                app.state.chat_model = chat_model
            # 未配置令牌时仅提供健康检查；业务入口明确拒绝，不偷偷生成默认令牌。
            async with httpx.AsyncClient(
                base_url=str(configuration.qdrant_url),
                timeout=configuration.qdrant_timeout_seconds,
                trust_env=False,
                follow_redirects=False,
            ) as client:
                app.state.qdrant_probe = QdrantProbe(client)
                yield
        finally:
            if chat_model is not None:
                await chat_model.close()
            if vector_client is not None:
                await run_in_threadpool(vector_client.close)
            if knowledge_service is not None:
                await run_in_threadpool(knowledge_service.close)

    app = FastAPI(
        title="EngRAG Studio",
        version="0.1.0.dev0",
        description="P1-A B05-B：固定发布代检索与带可追溯引用的证据问答。",
        lifespan=lifespan,
    )
    app.add_middleware(BusinessGuard, settings=configuration)
    app.include_router(router)
    app.include_router(index_router)
    app.include_router(retrieval_router)
    app.include_router(rag_router)

    @app.exception_handler(APIError)
    async def business_error(request: Request, error: APIError) -> JSONResponse:
        return JSONResponse(error.payload(request.state.request_id), status_code=error.status)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
        # 不返回框架默认 input 字段，避免把上传内容或调用方秘密反射到错误日志中。
        failure = APIError(422, "VALIDATION_ERROR", "请求参数无效")
        return JSONResponse(failure.payload(request.state.request_id), status_code=422)

    @app.get("/health/live", response_model=LivenessResponse, tags=["health"])
    async def live() -> LivenessResponse:
        return LivenessResponse()

    @app.get(
        "/health/ready",
        response_model=ReadinessResponse,
        responses={503: {"model": ReadinessResponse}},
        tags=["health"],
    )
    async def ready(request: Request) -> JSONResponse:
        available = await request.app.state.qdrant_probe.ready()
        response = ReadinessResponse(
            status="ready" if available else "unready",
            components=DependencyStatus(qdrant="up" if available else "down"),
        )
        return JSONResponse(
            status_code=200 if available else 503,
            content=response.model_dump(),
            headers={"Cache-Control": "no-store"},
        )

    return app
