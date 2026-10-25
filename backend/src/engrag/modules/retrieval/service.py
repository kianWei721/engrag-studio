"""复用索引查询内核；只在响应 gate 内构建 DTO，不重复模型/向量调用。"""

import logging
import time

from engrag.core.errors import APIError
from engrag.modules.indexing.service import IndexService
from engrag.modules.retrieval.schemas import (
    Evidence,
    QueryConfiguration,
    RetrievalResult,
    SourcePosition,
)

logger = logging.getLogger(__name__)


class RetrievalService:
    def __init__(self, index: IndexService):
        self.index = index

    def retrieve_locked(
        self, kb_id: str, query: str, top_k: int, trace_id: str, lock_wait_ms: float = 0
    ) -> dict:
        started = time.perf_counter()
        try:
            raw = self.index.search_locked(kb_id, query, top_k)
            evidence = []
            for rank, hit in enumerate(raw["hits"], 1):
                self.index.knowledge.read_policy.require(hit["document_id"])
                evidence.append(
                    Evidence(
                        knowledge_base_id=kb_id,
                        generation_id=raw["generation_id"],
                        document_id=hit["document_id"],
                        revision_id=hit["revision_id"],
                        chunk_set_id=hit["chunk_set_id"],
                        chunk_id=hit["chunk_id"],
                        title=hit["source_name"],
                        text=hit["text"],
                        position=SourcePosition(
                            **{
                                key: hit[key]
                                for key in (
                                    "start_char",
                                    "end_char",
                                    "start_byte",
                                    "end_byte",
                                    "start_line",
                                    "end_line",
                                )
                            }
                        ),
                        source_url=f"/api/v1/knowledge-bases/{kb_id}/revisions/{hit['revision_id']}/source",
                        chunk_sha256=hit["content_sha256"],
                        source_sha256=hit["source_sha256"],
                        rank=rank,
                        raw_score=hit["score"],
                    )
                )
            timings = {**raw["diagnostics"], "lock_wait_ms": lock_wait_ms}
            result = RetrievalResult(
                trace_id=trace_id,
                knowledge_base_id=kb_id,
                generation_id=raw["generation_id"],
                corpus_revision=raw["corpus_revision"],
                current_corpus_revision=raw["current_corpus_revision"],
                index_outdated=raw["index_outdated"],
                evidence_state="candidates" if evidence else "no_evidence",
                evidence=tuple(evidence),
                configuration=QueryConfiguration(
                    top_k=top_k,
                    embedding_fingerprint=raw["embedding_fingerprint"],
                    query_token_count=raw["query_token_count"],
                    max_query_tokens=raw["max_query_tokens"],
                ),
                diagnostics_ms=timings,
            )
            body = result.model_dump(mode="json")
            elapsed_ms = (time.perf_counter() - started) * 1000
            body["diagnostics_ms"]["dto_ms"] = max(0, elapsed_ms - timings["service_ms"])
            body["diagnostics_ms"]["total_ms"] = lock_wait_ms + elapsed_ms
            logger.info(
                "检索完成 trace_id=%s evidence_count=%d elapsed_ms=%.3f",
                trace_id,
                len(evidence),
                lock_wait_ms + elapsed_ms,
            )
            return body
        except APIError as error:
            logger.warning(
                "检索失败 trace_id=%s code=%s elapsed_ms=%.3f",
                trace_id,
                error.code,
                (time.perf_counter() - started) * 1000,
            )
            raise
        except Exception:
            logger.warning("证据构造失败 trace_id=%s", trace_id)
            raise APIError(503, "EVIDENCE_INVALID", "证据结构校验失败，未返回部分结果") from None
