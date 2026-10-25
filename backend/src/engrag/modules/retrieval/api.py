"""正式检索入口，沿用认证、模型启用开关及固定代响应边界。"""

from uuid import UUID

from fastapi import APIRouter, Depends, Request

from engrag.modules.indexing.api import EvidenceResponse, SearchInput, model_service
from engrag.modules.knowledge.api import business_access
from engrag.modules.retrieval.schemas import RetrievalInput, RetrievalResult
from engrag.modules.retrieval.service import RetrievalService

router = APIRouter(
    prefix="/api/v1/knowledge-bases/{kb_id}",
    tags=["retrieval"],
    dependencies=[Depends(business_access)],
)


@router.post("/retrieval", response_model=RetrievalResult)
def retrieve(kb_id: UUID, body: RetrievalInput, request: Request):
    index = model_service(request)
    retrieval = RetrievalService(index)
    return EvidenceResponse(
        index,
        str(kb_id),
        SearchInput(query=body.query, limit=body.top_k),
        prepare_result=lambda wait_ms: retrieval.retrieve_locked(
            str(kb_id), body.query, body.top_k, request.state.request_id, wait_ms
        ),
    )
