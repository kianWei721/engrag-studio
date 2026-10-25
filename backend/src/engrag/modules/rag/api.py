"""正式证据问答入口；发送前复核原代，不暴露供应商调试接口。"""

from uuid import UUID

from fastapi import APIRouter, Depends, Request

from engrag.core.errors import APIError
from engrag.modules.indexing.api import EvidenceResponse, SearchInput, model_service
from engrag.modules.knowledge.api import business_access
from engrag.modules.rag.schemas import AnswerInput, AnswerResult
from engrag.modules.rag.service import AnswerService

router = APIRouter(
    prefix="/api/v1/knowledge-bases/{kb_id}/rag",
    tags=["rag"],
    dependencies=[Depends(business_access)],
)


@router.post("/answers", response_model=AnswerResult)
async def answer(kb_id: UUID, body: AnswerInput, request: Request):
    index = model_service(request)
    model = getattr(request.app.state, "chat_model", None)
    if model is None:
        raise APIError(503, "LLM_NOT_CONFIGURED", "问答模型尚未启用")
    service = AnswerService(index, model, request.app.state.configuration)
    prepared = await service.prepare(str(kb_id), body, request.state.request_id)
    return EvidenceResponse(
        index,
        str(kb_id),
        SearchInput(query=body.query, limit=body.top_k),
        prepare_result=lambda wait: service.finalize(str(kb_id), prepared, wait),
        deadline=prepared.deadline,
    )
