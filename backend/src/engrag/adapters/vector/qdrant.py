"""同步 Qdrant Dense 适配；尚不负责业务授权或索引发布。"""

import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import NAMESPACE_URL, UUID, uuid5

from qdrant_client import QdrantClient, models


@dataclass(frozen=True)
class IndexScope:
    knowledge_base_id: UUID
    generation_id: UUID


@dataclass(frozen=True)
class DensePoint:
    chunk_id: UUID
    vector: tuple[float, ...]
    metadata: dict[str, str | int | float | bool | None]


@dataclass(frozen=True)
class SearchHit:
    chunk_id: UUID
    score: float
    metadata: dict[str, str | int | float | bool | None]


class QdrantVectorIndex:
    """调用方管理客户端生命周期；异步路由需在线程池中调用同步方法。"""

    _RESERVED_KEYS = frozenset({"knowledge_base_id", "generation_id", "chunk_id"})

    def __init__(self, client: QdrantClient, collection_name: str, dimension: int) -> None:
        if not collection_name.strip():
            raise ValueError("集合名不能为空")
        if isinstance(dimension, bool) or not isinstance(dimension, int) or dimension <= 0:
            raise ValueError("向量维度必须是正整数")
        self._client = client
        self._collection_name = collection_name
        self._dimension = dimension

    def create_collection(self) -> None:
        # 只创建新集合，已有集合由 SDK 明确报错，禁止隐式重建或清空。
        self._client.create_collection(
            collection_name=self._collection_name,
            vectors_config=models.VectorParams(
                size=self._dimension, distance=models.Distance.COSINE
            ),
        )

    def ensure_collection(self) -> None:
        if not self._client.collection_exists(self._collection_name):
            self.create_collection()
        self.check_collection()

    def check_collection(self) -> None:
        config = self._client.get_collection(self._collection_name).config.params.vectors
        if not isinstance(config, models.VectorParams) or (
            config.size != self._dimension or config.distance != models.Distance.COSINE
        ):
            raise ValueError("集合维度、向量名称或距离与固定代映射不兼容")

    @staticmethod
    def point_id(scope: IndexScope, chunk_id: UUID) -> str:
        identity = json.dumps(
            [str(scope.knowledge_base_id), str(scope.generation_id), str(chunk_id)]
        )
        return str(uuid5(NAMESPACE_URL, "engrag:point:" + identity))

    def upsert(self, scope: IndexScope, points: Sequence[DensePoint]) -> None:
        if not points:
            return
        records: list[models.PointStruct] = []
        for point in points:
            vector = self._validate_vector(point.vector)
            if self._RESERVED_KEYS.intersection(point.metadata):
                raise ValueError("元数据不能覆盖知识库、索引代或分块身份")
            # 身份包含范围，相同 chunk 在不同知识库或代中不会覆盖另一条记录。
            records.append(
                models.PointStruct(
                    id=self.point_id(scope, point.chunk_id),
                    vector=vector,
                    payload={
                        **point.metadata,
                        "knowledge_base_id": str(scope.knowledge_base_id),
                        "generation_id": str(scope.generation_id),
                        "chunk_id": str(point.chunk_id),
                    },
                )
            )
        result = self._client.upsert(
            collection_name=self._collection_name, points=records, wait=True
        )
        if result.status != models.UpdateStatus.COMPLETED:
            raise RuntimeError("Qdrant 写入尚未完成，不能据此发布索引")

    def search(
        self,
        scope: IndexScope,
        query: Sequence[float],
        *,
        limit: int = 5,
        document_ids: Sequence[str] | None = None,
    ) -> list[SearchHit]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("检索数量必须在 1 到 100 之间")
        result = self._client.query_points(
            collection_name=self._collection_name,
            query=self._validate_vector(query),
            query_filter=self._scope_filter(scope, document_ids),
            limit=limit,
            with_payload=True,
            with_vectors=False,
        )
        hits: list[SearchHit] = []
        seen = set()
        for point in result.points:
            payload = point.payload or {}
            # 再次核对范围；过滤不符合约束的响应时直接失败，避免误当作有效证据。
            if payload.get("knowledge_base_id") != str(scope.knowledge_base_id) or payload.get(
                "generation_id"
            ) != str(scope.generation_id):
                raise RuntimeError("Qdrant 响应的知识库或索引代不匹配")
            chunk_id = UUID(payload["chunk_id"])
            if (
                chunk_id in seen
                or str(point.id) != self.point_id(scope, chunk_id)
                or not math.isfinite(point.score)
            ):
                raise RuntimeError("Qdrant 返回重复、错误身份或非有限分数")
            seen.add(chunk_id)
            hits.append(
                SearchHit(
                    chunk_id=chunk_id,
                    score=point.score,
                    metadata={k: v for k, v in payload.items() if k not in self._RESERVED_KEYS},
                )
            )
        return hits

    def verify(self, scope: IndexScope, expected: dict[str, dict]) -> None:
        self.check_collection()
        if self.count(scope) != len(expected):
            raise RuntimeError("索引点数不完整")
        seen, offset, seen_offsets = set(), None, set()
        while True:
            records, offset = self._client.scroll(
                collection_name=self._collection_name,
                scroll_filter=self._scope_filter(scope),
                limit=128,
                offset=offset,
                with_payload=True,
                with_vectors=True,
            )
            for record in records:
                payload = record.payload or {}
                chunk_id = payload.get("chunk_id")
                if (
                    chunk_id not in expected
                    or chunk_id in seen
                    or (
                        str(record.id) != self.point_id(scope, UUID(chunk_id))
                        or payload
                        != {
                            **expected[chunk_id],
                            "chunk_id": chunk_id,
                            "knowledge_base_id": str(scope.knowledge_base_id),
                            "generation_id": str(scope.generation_id),
                        }
                    )
                ):
                    raise RuntimeError("索引点身份或来源清单不一致")
                self._validate_vector(record.vector)
                seen.add(chunk_id)
            if offset is None:
                break
            if not records or str(offset) in seen_offsets:
                raise RuntimeError("Qdrant 清单分页未推进")
            seen_offsets.add(str(offset))
        if seen != set(expected):
            raise RuntimeError("索引成员集合不完整")

    def delete_scope(self, scope: IndexScope) -> None:
        if not self._client.collection_exists(self._collection_name):
            return
        self.check_collection()
        result = self._client.delete(
            collection_name=self._collection_name,
            points_selector=models.FilterSelector(filter=self._scope_filter(scope)),
            wait=True,
        )
        if result.status != models.UpdateStatus.COMPLETED or self.count(scope) != 0:
            raise RuntimeError("范围回收尚未确认完成")

    def count(self, scope: IndexScope) -> int:
        return self._client.count(
            collection_name=self._collection_name,
            count_filter=self._scope_filter(scope),
            exact=True,
        ).count

    def _validate_vector(self, vector: Sequence[float]) -> list[float]:
        if len(vector) != self._dimension:
            raise ValueError("向量维度与集合配置不一致")
        if any(isinstance(value, bool) or not math.isfinite(value) for value in vector):
            raise ValueError("向量必须只包含有限数值")
        if not any(value != 0 for value in vector):
            raise ValueError("余弦检索不接受全零向量")
        return [float(value) for value in vector]

    @staticmethod
    def _scope_filter(
        scope: IndexScope, document_ids: Sequence[str] | None = None
    ) -> models.Filter:
        conditions = [
            models.FieldCondition(
                key="knowledge_base_id",
                match=models.MatchValue(value=str(scope.knowledge_base_id)),
            ),
            models.FieldCondition(
                key="generation_id", match=models.MatchValue(value=str(scope.generation_id))
            ),
        ]
        if document_ids is not None:
            conditions.append(
                models.FieldCondition(
                    key="document_id", match=models.MatchAny(any=list(document_ids))
                )
            )
        return models.Filter(must=conditions)
