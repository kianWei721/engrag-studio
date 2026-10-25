"""认证后接收有界原始文件流；没有 multipart 预解析或用户路径落盘。"""

from email.message import Message
from typing import TYPE_CHECKING, Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response, Security
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from engrag.core.errors import APIError
from engrag.core.security import MAX_UPLOAD_BYTES
from engrag.modules.knowledge.chunking import validate_filename
from engrag.modules.knowledge.schemas import (
    AttemptView,
    ChunkPage,
    ChunkSetView,
    DocumentView,
    ImportResult,
    KnowledgeBaseCreate,
    KnowledgeBaseView,
    RevisionView,
)

if TYPE_CHECKING:
    from engrag.modules.knowledge.service import KnowledgeService

bearer = HTTPBearer(auto_error=False)


def business_access(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Security(bearer)],
) -> None:
    # 真正的比较在 ASGI 入口完成，此处同时提供 Swagger 的 Bearer 契约和遗漏中间件时的拒绝。
    if not getattr(request.state, "authenticated", False):
        raise APIError(401, "UNAUTHORIZED", "需要有效的访问令牌")


def service(request: Request) -> "KnowledgeService":
    value = getattr(request.app.state, "knowledge_service", None)
    if value is None:
        raise APIError(503, "STORAGE_NOT_CONFIGURED", "业务存储尚未配置")
    return value


router = APIRouter(prefix="/api/v1", tags=["knowledge"], dependencies=[Depends(business_access)])


@router.post("/knowledge-bases", response_model=KnowledgeBaseView, status_code=201)
def create_knowledge_base(body: KnowledgeBaseCreate, request: Request):
    return service(request).create_knowledge_base(body.name)


@router.get("/knowledge-bases", response_model=list[KnowledgeBaseView])
def list_knowledge_bases(
    request: Request, offset: int = Query(0, ge=0), limit: int = Query(200, ge=1, le=200)
):
    return service(request).list_knowledge_bases(offset, limit)


@router.get("/knowledge-bases/{kb_id}", response_model=KnowledgeBaseView)
def get_knowledge_base(kb_id: UUID, request: Request):
    return service(request).get_knowledge_base(str(kb_id))


@router.get("/knowledge-bases/{kb_id}/documents", response_model=list[DocumentView])
def list_documents(
    kb_id: UUID,
    request: Request,
    offset: int = Query(0, ge=0),
    limit: int = Query(200, ge=1, le=200),
):
    return service(request).list_documents(str(kb_id), offset, limit)


@router.post(
    "/knowledge-bases/{kb_id}/documents",
    response_model=ImportResult,
    responses={201: {"model": ImportResult}},
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
            },
        }
    },
)
async def upload_document(kb_id: UUID, request: Request, filename: str = Query(...)):
    validate_filename(filename)
    encodings = request.headers.getlist("content-encoding")
    if len(encodings) > 1 or (encodings and encodings[0].strip().lower() != "identity"):
        raise APIError(415, "UNSUPPORTED_ENCODING", "不接受压缩上传")
    header = Message()
    header["content-type"] = request.headers.get("content-type", "application/octet-stream")
    if header.get_content_type() not in {"text/plain", "text/markdown", "application/octet-stream"}:
        raise APIError(415, "UNSUPPORTED_MEDIA_TYPE", "只接受原始 Markdown 或 TXT 文件流")
    if header.get_content_charset() not in (None, "utf-8", "utf8"):
        raise APIError(415, "UNSUPPORTED_ENCODING", "声明的字符集必须为 UTF-8")
    value = service(request)
    data = bytearray()
    try:
        async for part in request.stream():
            data.extend(part)
            if len(data) > MAX_UPLOAD_BYTES:
                raise APIError(413, "FILE_TOO_LARGE", "单文件不能超过 1 MiB")
    except ClientDisconnect:
        raise APIError(400, "UPLOAD_INTERRUPTED", "文件接收未完成") from None
    result = await run_in_threadpool(value.ingest, str(kb_id), filename, bytes(data))
    body = ImportResult.model_validate(result).model_dump(mode="json")
    return JSONResponse(body, status_code=200 if result["revision_reused"] else 201)


@router.get(
    "/knowledge-bases/{kb_id}/documents/{document_id}/revisions", response_model=list[RevisionView]
)
def list_revisions(
    kb_id: UUID,
    document_id: UUID,
    request: Request,
    offset: int = Query(0, ge=0),
    limit: int = Query(200, ge=1, le=200),
):
    return service(request).list_revisions(str(kb_id), str(document_id), offset, limit)


@router.get(
    "/knowledge-bases/{kb_id}/revisions/{revision_id}/chunk-sets", response_model=list[ChunkSetView]
)
def list_chunk_sets(
    kb_id: UUID,
    revision_id: UUID,
    request: Request,
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=200),
):
    return service(request).list_chunk_sets(str(kb_id), str(revision_id), offset, limit)


@router.get("/knowledge-bases/{kb_id}/revisions/{revision_id}", response_model=RevisionView)
def get_revision(kb_id: UUID, revision_id: UUID, request: Request):
    return service(request).get_revision(str(kb_id), str(revision_id))


@router.get("/knowledge-bases/{kb_id}/revisions/{revision_id}/source")
def get_source(kb_id: UUID, revision_id: UUID, request: Request) -> Response:
    data = service(request).source(str(kb_id), str(revision_id))
    return Response(
        data,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="revision-{revision_id}.txt"',
            "Cache-Control": "no-store",
        },
    )


@router.get(
    "/knowledge-bases/{kb_id}/revisions/{revision_id}/chunk-sets/{chunk_set_id}/chunks",
    response_model=ChunkPage,
)
def get_chunks(
    kb_id: UUID,
    revision_id: UUID,
    chunk_set_id: UUID,
    request: Request,
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=200),
):
    return service(request).chunks(str(kb_id), str(revision_id), str(chunk_set_id), offset, limit)


@router.get("/knowledge-bases/{kb_id}/imports/{attempt_id}", response_model=AttemptView)
def get_attempt(kb_id: UUID, attempt_id: UUID, request: Request):
    return service(request).get_attempt(str(kb_id), str(attempt_id))
