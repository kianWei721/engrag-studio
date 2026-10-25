"""Linux 容器中的官方 SDK 分阶段验证；容器重启必须由授权宿主单独完成。"""

import argparse
import json
import math
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit
from uuid import UUID, uuid4

if TYPE_CHECKING:
    from qdrant_client import QdrantClient

PROJECT_ROOT = Path(__file__).resolve().parents[3]
EVIDENCE_PATH = PROJECT_ROOT / ".cache" / "test-results" / "linux-qdrant-persistence.json"
KIND = "numeric_vector_seed_and_new_client_readback_not_embedding_quality"


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _write(report: dict) -> None:
    EVIDENCE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = EVIDENCE_PATH.with_name(f"{EVIDENCE_PATH.name}.{uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8"
    )
    os.replace(temporary, EVIDENCE_PATH)


def _archive_existing() -> None:
    if EVIDENCE_PATH.exists():
        history = EVIDENCE_PATH.parent / "history"
        history.mkdir(parents=True, exist_ok=True)
        archive = history / f"linux-qdrant-persistence-{uuid4().hex}.json"
        archive.write_bytes(EVIDENCE_PATH.read_bytes())


def _record_rejected_phase(phase: str, run_id: str, url: str, error: Exception) -> None:
    try:
        existing = json.loads(EVIDENCE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        existing = {}
    if existing.get("kind") == KIND and existing.get("run_id") == run_id:
        report = existing
    else:
        _archive_existing()
        report = {
            "schema_version": 1,
            "kind": KIND,
            "run_id": run_id,
            "status": "failed",
            "qdrant_url": url,
            "ownership": {"created": False},
            "cleanup": {"status": "not_created"},
        }
    # 参数、运行身份或 manifest 检查失败也留下失败记录，不据此清理任何资源。
    if phase != "cleanup":
        report["status"] = "failed"
    else:
        report["cleanup"] = {"status": "failed", "error": _error(error)}
    last = report.get("last_invocation", {})
    if last.get("phase") != phase or last.get("status") != "failed":
        _event(report, phase, "failed", error=_error(error))
    else:
        _write(report)


def _event(report: dict, phase: str, status: str, **details) -> None:
    event = {"phase": phase, "status": status, "at_utc": _now(), **details}
    report.setdefault("events", []).append(event)
    report["last_invocation"] = event
    _write(report)


def _error(error: Exception) -> dict:
    return {"type": type(error).__name__, "message": str(error)}


def _url() -> str:
    value = os.environ.get("ENGRAG_TEST_QDRANT_URL", "")
    parsed = urlsplit(value)
    _require(parsed.scheme == "http" and bool(parsed.hostname), "必须提供明确的测试服务 HTTP 地址")
    _require(parsed.port == 6333, "测试服务端口必须是 6333")
    _require(
        parsed.path in ("", "/") and not parsed.query and not parsed.fragment, "只允许服务根地址"
    )
    _require(parsed.username is None and parsed.password is None, "测试地址不能包含凭据")
    return value.rstrip("/")


def _client(url: str) -> "QdrantClient":
    # 延迟导入使依赖导入失败也能写入本次运行的失败证据。
    from qdrant_client import QdrantClient

    return QdrantClient(url=url, timeout=5, trust_env=False)


def _load(run_id: str, url: str) -> dict:
    report = json.loads(EVIDENCE_PATH.read_text(encoding="utf-8"))
    _require(report.get("schema_version") == 1 and report.get("kind") == KIND, "证据格式不匹配")
    _require(report.get("run_id") == run_id, "证据属于另一轮运行，拒绝复用或清理")
    _require(report.get("qdrant_url") == url, "测试端点与本次 seed 不一致")
    collection = report.get("collection", "")
    _require(collection.startswith("engrag_test_"), "拒绝访问非本测试集合")
    identifier = collection.removeprefix("engrag_test_")
    _require(len(identifier) == 32 and UUID(identifier).hex == identifier, "集合身份不是有效 UUID")
    ownership = report.get("ownership", {})
    _require(ownership.get("run_id") == run_id, "集合所有权运行身份不一致")
    _require(ownership.get("collection") == collection, "集合所有权名称不一致")
    UUID(report["scope"]["knowledge_base_id"])
    UUID(report["scope"]["generation_id"])
    return report


def _snapshot(client: "QdrantClient", report: dict) -> dict:
    from engrag.adapters.vector.qdrant import IndexScope, QdrantVectorIndex

    scope = IndexScope(
        UUID(report["scope"]["knowledge_base_id"]), UUID(report["scope"]["generation_id"])
    )
    collection = report["collection"]
    records, offset = client.scroll(
        collection_name=collection, limit=3, with_vectors=True, with_payload=True
    )
    _require(offset is None, "集合中出现了超出本次样本的记录")
    index = QdrantVectorIndex(client, collection, 3)
    hits = index.search(scope, (1.0, 0.3, 0.1), limit=2)
    return {
        "count": client.count(collection_name=collection, exact=True).count,
        "scope_count": index.count(scope),
        "points": sorted(
            [
                {"id": str(record.id), "vector": record.vector, "payload": record.payload}
                for record in records
            ],
            key=lambda point: point["id"],
        ),
        "search": [
            {"chunk_id": str(hit.chunk_id), "score": hit.score, "metadata": hit.metadata}
            for hit in hits
        ],
    }


def _validate_source(report: dict, snapshot: dict) -> None:
    _require(snapshot["count"] == snapshot["scope_count"] == 2, "精确记录数量不是 2")
    _require(len(snapshot["points"]) == 2, "读取的记录数量不是 2")
    _require(len({point["id"] for point in snapshot["points"]}) == 2, "向量记录身份重复")
    actual = {point["payload"]["chunk_id"]: point for point in snapshot["points"]}
    for source in report["source_points"]:
        point = actual[source["chunk_id"]]
        UUID(point["id"])
        expected_payload = {**source["metadata"], **report["scope"], "chunk_id": source["chunk_id"]}
        _require(point["payload"] == expected_payload, "原始 payload 读回不一致")
        _require(len(point["vector"]) == 3, "向量维度读回不一致")
        _require(
            all(
                math.isclose(a, b, abs_tol=1e-6)
                for a, b in zip(point["vector"], source["vector"], strict=True)
            ),
            "原始向量读回不一致",
        )
    _require(
        [hit["chunk_id"] for hit in snapshot["search"]]
        == [point["chunk_id"] for point in report["source_points"]],
        "查询排序不符合可控向量的预期",
    )
    for hit, source in zip(snapshot["search"], report["source_points"], strict=True):
        _require(hit["metadata"] == source["metadata"], "查询返回的元数据不一致")
        _require(math.isfinite(hit["score"]), "查询分数不是有限数值")
    _require(snapshot["search"][0]["score"] > snapshot["search"][1]["score"], "排序分数不正确")


def _cleanup_owned(client: "QdrantClient", report: dict) -> None:
    ownership = report["ownership"]
    _require(ownership.get("created") is True, "没有本次创建成功的集合所有权")
    _require(ownership["run_id"] == report["run_id"], "集合运行身份不一致")
    _require(ownership["collection"] == report["collection"], "集合名称不一致")
    collection = report["collection"]
    if not client.collection_exists(collection_name=collection):
        report["cleanup"] = {"status": "cleaned", "result": "already_absent", "at_utc": _now()}
        return
    count = client.count(collection_name=collection, exact=True).count
    records, offset = client.scroll(
        collection_name=collection, limit=3, with_payload=True, with_vectors=False
    )
    _require(offset is None and count == len(records) <= 2, "拒绝清理含额外记录的集合")
    allowed_chunks = {point["chunk_id"] for point in report["source_points"]}
    for record in records:
        payload = record.payload or {}
        _require(payload.get("verification_run_id") == report["run_id"], "记录不属于本次运行")
        _require(payload.get("chunk_id") in allowed_chunks, "记录不属于本次分块")
        for key, value in report["scope"].items():
            _require(payload.get(key) == value, "记录范围与本次所有权不一致")
    _require(client.delete_collection(collection_name=collection) is True, "集合清理未确认成功")
    report["cleanup"] = {
        "status": "cleaned",
        "result": "deleted_owned_collection",
        "at_utc": _now(),
    }


def _seed(run_id: str, url: str) -> None:
    if EVIDENCE_PATH.exists():
        try:
            previous = json.loads(EVIDENCE_PATH.read_text(encoding="utf-8"))
        except ValueError:
            previous = {}
        _require(previous.get("run_id") != run_id, "每次 seed 必须使用新的运行 UUID")
    collection = f"engrag_test_{uuid4().hex}"
    report = {
        "schema_version": 1,
        "kind": KIND,
        "run_id": run_id,
        "status": "preparing",
        "collection": collection,
        "qdrant_url": url,
        "created_at_utc": _now(),
        "scope": {"knowledge_base_id": str(uuid4()), "generation_id": str(uuid4())},
        "ownership": {"created": False, "run_id": run_id, "collection": collection},
        "cleanup": {"status": "not_created"},
        "source_points": [
            {
                "chunk_id": str(uuid4()),
                "vector": [1.0, 0.0, 0.0],
                "metadata": {
                    "title": "Linux持久化甲",
                    "line": 1,
                    "ok": True,
                    "verification_run_id": run_id,
                },
            },
            {
                "chunk_id": str(uuid4()),
                "vector": [0.0, 1.0, 0.0],
                "metadata": {
                    "title": "Linux持久化乙",
                    "ratio": 0.5,
                    "optional": None,
                    "verification_run_id": run_id,
                },
            },
        ],
    }
    # 新 seed 先归档旧证据；从不依据旧证据删除集合，也不继承旧 passed 状态。
    _archive_existing()
    _event(report, "seed", "running")
    client = None
    created = False
    try:
        from engrag.adapters.vector.qdrant import DensePoint, IndexScope, QdrantVectorIndex

        client = _client(url)
        index = QdrantVectorIndex(client, collection, 3)
        index.create_collection()
        created = True
        report["ownership"]["created"] = True
        report["cleanup"] = {"status": "pending"}
        _write(report)
        scope = IndexScope(
            UUID(report["scope"]["knowledge_base_id"]), UUID(report["scope"]["generation_id"])
        )
        index.upsert(
            scope,
            [
                DensePoint(UUID(point["chunk_id"]), tuple(point["vector"]), point["metadata"])
                for point in report["source_points"]
            ],
        )
        report["before"] = _snapshot(client, report)
        _validate_source(report, report["before"])
        report["status"] = "seeded"
        _event(report, "seed", "seeded")
    except Exception as error:
        report["status"] = "failed"
        if created and client is not None:
            try:
                _cleanup_owned(client, report)
            except Exception as cleanup_error:
                report["cleanup"] = {"status": "failed", "error": _error(cleanup_error)}
        _event(report, "seed", "failed", error=_error(error))
        raise
    finally:
        if client is not None:
            client.close()


def _verify(run_id: str, url: str) -> None:
    report = _load(run_id, url)
    _require(report["ownership"].get("created") is True, "seed 未确认创建成功")
    _require(report.get("status") == "seeded", "只允许验证本次已成功 seed 且未验证的证据")
    _require(report.get("cleanup", {}).get("status") == "pending", "集合已经清理或状态异常")
    report["status"] = "verifying"
    _event(report, "verify", "running")
    client = None
    try:
        client = _client(url)
        report["after"] = _snapshot(client, report)
        _validate_source(report, report["after"])
        _require(
            report["after"]["points"] == report["before"]["points"],
            "前后记录身份、向量或payload不一致",
        )
        for actual, expected in zip(
            report["after"]["search"], report["before"]["search"], strict=True
        ):
            _require(actual["chunk_id"] == expected["chunk_id"], "前后查询排序不一致")
            _require(actual["metadata"] == expected["metadata"], "前后查询元数据不一致")
            _require(
                math.isclose(actual["score"], expected["score"], abs_tol=1e-6), "前后查询分数不一致"
            )
        report["status"] = "passed"
        report["verification_scope"] = "new_sdk_client_readback_after_host_controlled_restart"
        _event(report, "verify", "passed")
    except Exception as error:
        report["status"] = "failed"
        _event(report, "verify", "failed", error=_error(error))
        raise
    finally:
        if client is not None:
            client.close()


def _cleanup(run_id: str, url: str) -> None:
    report = _load(run_id, url)
    client = None
    try:
        if report.get("cleanup", {}).get("status") == "cleaned":
            _event(report, "cleanup", "already_cleaned")
            return
        if report["ownership"].get("created") is not True:
            report["cleanup"] = {"status": "not_created"}
            _event(report, "cleanup", "not_created")
            return
        client = _client(url)
        _cleanup_owned(client, report)
        _event(report, "cleanup", "cleaned")
    except Exception as error:
        # 清理失败单独记录，不把已经验证的 passed/failed 改成其他结论。
        report["cleanup"] = {"status": "failed", "error": _error(error)}
        _event(report, "cleanup", "failed", error=_error(error))
        raise
    finally:
        if client is not None:
            client.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", required=True, choices=("seed", "verify", "cleanup"))
    parser.add_argument("--run-id", default=os.environ.get("ENGRAG_PERSISTENCE_RUN_ID"))
    arguments = parser.parse_args()
    if not arguments.run_id:
        parser.error("必须提供 --run-id 或 ENGRAG_PERSISTENCE_RUN_ID，禁止复用未知运行证据")
    try:
        run_id = str(UUID(arguments.run_id))
    except ValueError:
        parser.error("运行身份必须是有效 UUID")
    url = ""
    try:
        url = _url()
        {"seed": _seed, "verify": _verify, "cleanup": _cleanup}[arguments.phase](run_id, url)
    except Exception as error:
        _record_rejected_phase(arguments.phase, run_id, url, error)
        print(f"{arguments.phase} failed: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    print(json.dumps({"phase": arguments.phase, "run_id": run_id, "evidence": str(EVIDENCE_PATH)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
