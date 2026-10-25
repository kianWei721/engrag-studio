"""验证 Dense 适配器的边界、范围校验和写入完成语义。"""

from unittest.mock import Mock
from uuid import uuid4

import pytest
from qdrant_client import QdrantClient, models
from qdrant_client.http.models.models import QueryResponse

from engrag.adapters.vector.qdrant import DensePoint, IndexScope, QdrantVectorIndex


@pytest.fixture
def sdk() -> Mock:
    client = Mock(spec=QdrantClient)
    client.upsert.return_value = models.UpdateResult(
        operation_id=1, status=models.UpdateStatus.COMPLETED
    )
    return client


@pytest.fixture
def scope() -> IndexScope:
    return IndexScope(uuid4(), uuid4())


@pytest.mark.parametrize("dimension", [0, -1, True, 1.5])
def test_invalid_dimensions_are_rejected(sdk: Mock, dimension) -> None:
    with pytest.raises(ValueError):
        QdrantVectorIndex(sdk, "test", dimension)


def test_empty_collection_name_is_rejected(sdk: Mock) -> None:
    with pytest.raises(ValueError):
        QdrantVectorIndex(sdk, "  ", 3)


@pytest.mark.parametrize(
    "vector",
    [
        (),
        (1.0, 0.0),
        (0.0, 0.0, 0.0),
        (True, 0.0, 1.0),
        (float("nan"), 0.0, 1.0),
        (float("inf"), 0.0, 1.0),
    ],
)
def test_invalid_vectors_never_reach_storage(sdk: Mock, scope: IndexScope, vector) -> None:
    index = QdrantVectorIndex(sdk, "test", 3)
    with pytest.raises(ValueError):
        index.upsert(scope, [DensePoint(uuid4(), vector, {})])

    sdk.upsert.assert_not_called()


@pytest.mark.parametrize("key", ["knowledge_base_id", "generation_id", "chunk_id"])
def test_metadata_cannot_override_scope_identity(sdk: Mock, scope: IndexScope, key: str) -> None:
    index = QdrantVectorIndex(sdk, "test", 3)
    with pytest.raises(ValueError):
        index.upsert(scope, [DensePoint(uuid4(), (1.0, 0.0, 0.0), {key: "other"})])

    sdk.upsert.assert_not_called()


def test_entire_batch_is_validated_before_writing(sdk: Mock, scope: IndexScope) -> None:
    index = QdrantVectorIndex(sdk, "test", 3)
    with pytest.raises(ValueError):
        index.upsert(
            scope,
            [DensePoint(uuid4(), (1.0, 0.0, 0.0), {}), DensePoint(uuid4(), (0.0,), {})],
        )

    sdk.upsert.assert_not_called()


def test_empty_batch_does_not_write(sdk: Mock, scope: IndexScope) -> None:
    QdrantVectorIndex(sdk, "test", 3).upsert(scope, [])

    sdk.upsert.assert_not_called()


def test_write_requires_completed_status(sdk: Mock, scope: IndexScope) -> None:
    sdk.upsert.return_value = models.UpdateResult(
        operation_id=1, status=models.UpdateStatus.ACKNOWLEDGED
    )
    with pytest.raises(RuntimeError, match="尚未完成"):
        QdrantVectorIndex(sdk, "test", 3).upsert(scope, [DensePoint(uuid4(), (1.0, 0.0, 0.0), {})])

    assert sdk.upsert.call_args.kwargs["wait"] is True


@pytest.mark.parametrize("limit", [0, 101, True, 1.5])
def test_invalid_search_limits_do_not_query(sdk: Mock, scope: IndexScope, limit) -> None:
    with pytest.raises(ValueError):
        QdrantVectorIndex(sdk, "test", 3).search(scope, (1.0, 0.0, 0.0), limit=limit)

    sdk.query_points.assert_not_called()


def test_response_with_different_scope_is_rejected(sdk: Mock, scope: IndexScope) -> None:
    sdk.query_points.return_value = QueryResponse(
        points=[
            models.ScoredPoint(
                id=str(uuid4()),
                version=1,
                score=1.0,
                payload={
                    "knowledge_base_id": str(uuid4()),
                    "generation_id": str(scope.generation_id),
                    "chunk_id": str(uuid4()),
                },
            )
        ]
    )
    with pytest.raises(RuntimeError, match="不匹配"):
        QdrantVectorIndex(sdk, "test", 3).search(scope, (1.0, 0.0, 0.0))


def test_existing_collection_error_is_propagated_without_recreation(sdk: Mock) -> None:
    sdk.create_collection.side_effect = RuntimeError("集合已存在")

    with pytest.raises(RuntimeError, match="集合已存在"):
        QdrantVectorIndex(sdk, "test", 3).create_collection()

    sdk.delete_collection.assert_not_called()
