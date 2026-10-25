"""B3单文档、单次真实RAG联调；不运行20题或自动重复生成。"""

import hashlib
import json
import secrets
import sys
import time
from datetime import UTC, datetime
from uuid import uuid4

import httpx
from production_server import production_server

from engrag.core.config import PROJECT_ROOT


def main(stage: str = "b3") -> None:
    if stage not in {"b3", "b3-128"}:
        raise ValueError("未知的受控联调批次")
    directory = PROJECT_ROOT / ".cache/test-results/b05-b" / stage
    previous = None
    if stage == "b3-128":
        previous = json.loads((directory.parent / "b3/result.json").read_text())
        if previous.get("response", {}).get("error", {}).get("code") != "MODEL_OUTPUT_INCOMPLETE":
            raise RuntimeError("前次失败记录与补充授权不符")
    output = directory / "result.json"
    if output.exists():
        raise RuntimeError("已有B3结果，拒绝覆盖或重复生成")
    dataset = json.loads((PROJECT_ROOT / "evals/datasets/dense-retrieval-v1.json").read_text())
    source = next(doc for doc in dataset["documents"] if doc["id"] == "redis")
    question = next(case for case in dataset["cases"] if case["id"] == "A04")["query"]
    manifest = json.loads((PROJECT_ROOT / ".cache/test-results/ollama-model.json").read_text())
    token = secrets.token_urlsafe(32)
    log = directory / "uvicorn.log"
    report = {
        "status": "running",
        "kind": "real_tcp_e5_qdrant_ollama_single_rag",
        "started_utc": datetime.now(UTC).isoformat(),
        "is_mock": False,
        "dataset_case": "A04",
        "dataset_source": "redis.md",
        "source_sha256": hashlib.sha256(source["content"].encode()).hexdigest(),
        "max_output_tokens": 128 if previous else 64,
        "reused_existing_index": bool(previous),
    }

    def phase(name: str):
        (directory / "phase.json").write_text(
            json.dumps({"phase": name, "time_utc": datetime.now(UTC).isoformat()})
        )

    try:
        with httpx.Client(
            base_url="http://engrag-ollama:11434", trust_env=False, timeout=5
        ) as metadata:
            loaded_before = metadata.get("/api/ps").json()
            assert len(loaded_before.get("models", [])) <= 1
            assert all(item["name"] == "qwen3:1.7b" for item in loaded_before.get("models", []))
            report["loaded_before"] = loaded_before
        phase("production_startup")
        environment = {
            "ENGRAG_ACCESS_TOKEN": token,
            "ENGRAG_DATA_DIR": str(
                (directory.parent / "b3/store") if previous else directory / "store"
            ),
            "ENGRAG_QDRANT_URL": "http://qdrant:6333",
            "ENGRAG_EMBEDDING_ENABLED": "true",
            "ENGRAG_LLM_MODE": "ollama",
            "ENGRAG_OLLAMA_URL": "http://engrag-ollama:11434",
            "ENGRAG_OLLAMA_MODEL_DIGEST": manifest["model_info"]["digest"],
            "ENGRAG_LLM_CONTEXT_TOKENS": "2048",
            "ENGRAG_LLM_MAX_OUTPUT_TOKENS": str(report["max_output_tokens"]),
            "ENGRAG_LLM_MAX_CALLS": "1",
            "ENGRAG_LLM_TIMEOUT_SECONDS": "90",
            "ENGRAG_RAG_TIMEOUT_SECONDS": "120",
        }
        with production_server(environment, log) as (base, _, startup_ms):
            report["startup_ms"] = startup_ms
            with httpx.Client(
                base_url=base,
                headers={"Authorization": f"Bearer {token}"},
                timeout=120,
                trust_env=False,
                follow_redirects=False,
            ) as api:
                assert api.get("/health/ready").status_code == 200
                if previous:
                    kb = previous["generation"]["knowledge_base_id"]
                else:
                    created = api.post(
                        "/api/v1/knowledge-bases", json={"name": "B05-B3 redis single"}
                    )
                    assert created.status_code == 201
                    kb = created.json()["id"]
                kb_base = f"/api/v1/knowledge-bases/{kb}"
                if previous:
                    active = api.get(kb_base + "/indexes/active")
                    assert active.status_code == 200
                    report["generation"] = active.json()["generation"]
                    assert report["generation"] == previous["generation"]
                    report["index_build_ms"] = None
                else:
                    phase("single_document_import")
                    imported = api.post(
                        kb_base + "/documents",
                        params={"filename": "redis.md"},
                        content=source["content"].encode(),
                    )
                    assert imported.status_code == 201
                    phase("single_document_real_e5_index")
                    index_started = time.perf_counter()
                    built = api.post(kb_base + "/index-builds", json={"request_id": str(uuid4())})
                    report["index_build_ms"] = (time.perf_counter() - index_started) * 1000
                    assert built.status_code == 200, "真实索引构建未成功"
                    report["generation"] = built.json()["generation"]
                assert report["generation"]["expected_points"] == 1
                phase("single_real_rag_request")
                request = {"query": question, "top_k": 1}
                report["request"] = {"path": kb_base + "/rag/answers", "body": request}
                request_started = time.perf_counter()
                response = api.post(report["request"]["path"], json=request)
                report["http_elapsed_ms"] = (time.perf_counter() - request_started) * 1000
                report["http_status"] = response.status_code
                report["response"] = response.json()
                assert response.status_code == 200, "唯一一次真实问答返回错误，保留结果不重试"
                body = response.json()
                assert body["status"] == "answered" and body["citations"]
                assert body["generation_id"] == report["generation"]["id"]
                assert body["configuration"]["model_calls"] == 1
                assert body["model_info"]["is_mock"] is False
                assert body["usage"]["eval_count"] > 0
                for citation in body["citations"]:
                    evidence = citation["evidence"]
                    assert evidence["source_url"].startswith(kb_base + "/revisions/")
                    original = api.get(evidence["source_url"]).content
                    position = evidence["position"]
                    assert original == source["content"].encode()
                    assert (
                        original[position["start_byte"] : position["end_byte"]].decode()
                        == evidence["text"]
                    )
                    assert hashlib.sha256(original).hexdigest() == evidence["source_sha256"]
                    assert citation["quote"] in evidence["text"]
                report["fact_review"] = {
                    "status": "pending_inspection_of_actual_answer",
                    "expected_fact": (
                        "After a successful database update, "
                        "invalidate the corresponding cache entry."
                    ),
                    "scope": "单个公开合成事实，不是B05-C答案准确率评测或用户人工确认",
                }
                with httpx.Client(
                    base_url="http://engrag-ollama:11434", trust_env=False, timeout=5
                ) as metadata:
                    loaded_after = metadata.get("/api/ps").json()
                    assert len(loaded_after.get("models", [])) == 1
                    runtime = loaded_after["models"][0]
                    assert (
                        runtime["name"] == "qwen3:1.7b"
                        and runtime["context_length"] == 2048
                        and runtime["size_vram"] == 0
                    )
                    report["loaded_after"] = loaded_after
        assert token not in log.read_text(encoding="utf-8")
        report.update(
            status="passed", real_rag_requests=1, auto_retries=0, lifespan_shutdown_completed=True
        )
        phase("completed_no_more_load")
    except BaseException as error:
        report.update(status="failed", error_type=type(error).__name__)
        phase("failed_no_retry")
        raise
    finally:
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(
            json.dumps(
                {
                    "status": report["status"],
                    "http_status": report.get("http_status"),
                    "http_elapsed_ms": report.get("http_elapsed_ms"),
                }
            )
        )


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "b3")
