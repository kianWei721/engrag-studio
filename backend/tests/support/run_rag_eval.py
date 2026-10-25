"""分批运行固定20题，透明旁观真实Adapter；每题只运行一次。"""

import hashlib
import json
import secrets
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from pydantic import SecretStr

from engrag.adapters.chat.ollama import OllamaChatModel
from engrag.core.config import PROJECT_ROOT, Settings
from engrag.evaluation.observation import RecordingTransport, export_records
from engrag.evaluation.rag import provider_fields, source_valid, technical_scores
from engrag.evaluation.retrieval import dataset_hash
from engrag.main import create_app
from engrag.modules.rag import service as rag_module
from engrag.modules.retrieval.service import RetrievalService

ROOT = PROJECT_ROOT / ".cache/test-results/b05-c"
CONFIG_PATH = PROJECT_ROOT / "evals/configs/rag-smoke-v1.json"
RUBRIC_PATH = PROJECT_ROOT / "evals/datasets/rag-smoke-v1-rubric.json"


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write(path: Path, value: dict) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def input_identity(config: dict) -> dict:
    paths = [
        CONFIG_PATH,
        RUBRIC_PATH,
        PROJECT_ROOT / config["dataset"],
        PROJECT_ROOT / config["label_file"],
        PROJECT_ROOT / "backend/src/engrag/modules/rag/service.py",
        PROJECT_ROOT / "backend/src/engrag/modules/rag/schemas.py",
        PROJECT_ROOT / "backend/src/engrag/adapters/chat/ollama.py",
        PROJECT_ROOT / "backend/src/engrag/evaluation/observation.py",
        PROJECT_ROOT / "backend/src/engrag/evaluation/rag.py",
        Path(__file__).resolve(),
        PROJECT_ROOT / "backend/uv.lock",
    ]
    return {
        str(path.relative_to(PROJECT_ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in paths
    }


def wait_resource_permit(directory: Path, case_id: str) -> None:
    nonce = uuid4().hex
    requests = directory / "resource-requests"
    permits = directory / "resource-permits"
    requests.mkdir(exist_ok=True)
    permits.mkdir(exist_ok=True)
    write(requests / f"{case_id}-{nonce}.json", {"case_id": case_id, "nonce": nonce})
    until = time.monotonic() + 45
    while time.monotonic() < until:
        permit = permits / f"{nonce}.json"
        if permit.exists():
            try:
                data = read(permit)
                age = (datetime.now(UTC) - datetime.fromisoformat(data["time_utc"])).total_seconds()
                if data.get("nonce") == nonce and 0 <= age < 20:
                    if data.get("allowed") is not True:
                        raise RuntimeError("宿主资源未准入")
                    return
            except (ValueError, KeyError):
                pass
        time.sleep(0.25)
    raise RuntimeError("未取得最新宿主资源许可，不发送请求")


def prepare_fixture(api: TestClient, dataset: dict) -> dict:
    fixture = {
        "kb_ids": {},
        "document_ids": {},
        "revision_ids": {},
        "generations": {},
        "chunks": {},
    }
    for kb in sorted({doc["kb"] for doc in dataset["documents"]}):
        response = api.post("/api/v1/knowledge-bases", json={"name": f"B05-C-{kb}"})
        response.raise_for_status()
        fixture["kb_ids"][kb] = response.json()["id"]
    for doc in dataset["documents"]:
        kb_id = fixture["kb_ids"][doc["kb"]]
        response = api.post(
            f"/api/v1/knowledge-bases/{kb_id}/documents",
            params={"filename": doc["filename"]},
            content=doc["content"].encode(),
        )
        response.raise_for_status()
        fixture["document_ids"][doc["id"]] = response.json()["document_id"]
        fixture["revision_ids"][doc["id"]] = response.json()["revision"]["id"]
    for kb, kb_id in fixture["kb_ids"].items():
        response = api.post(
            f"/api/v1/knowledge-bases/{kb_id}/index-builds", json={"request_id": str(uuid4())}
        )
        response.raise_for_status()
        fixture["generations"][kb] = response.json()["generation"]
        for member in fixture["generations"][kb]["members"]:
            chunks = api.get(
                f"/api/v1/knowledge-bases/{kb_id}/revisions/{member['revision_id']}/chunk-sets/{member['chunk_set_id']}/chunks"
            )
            chunks.raise_for_status()
            for item in chunks.json()["items"]:
                fixture["chunks"][item["id"]] = item
    return fixture


def run(batch: str) -> None:
    config = read(CONFIG_PATH)
    dataset = read(PROJECT_ROOT / config["dataset"])
    rubric = read(RUBRIC_PATH)
    if dataset_hash(dataset) != config["dataset_sha256"]:
        raise RuntimeError("原题集或标注变化，禁止运行")
    identity = input_identity(config)
    frozen_path = ROOT / "frozen-inputs.json"
    if batch == "prepare":
        if frozen_path.exists():
            raise RuntimeError("评测配置已冻结，不重建或覆盖")
        write(
            frozen_path,
            {
                "config": config,
                "hashes": identity,
                "semantic_annotation_status": "assistant_draft_pending_user_review",
            },
        )
    elif read(frozen_path)["hashes"] != identity:
        raise RuntimeError("配置、提示词或评分规则发生变化，拒绝混合结果")
    directory = ROOT / batch
    cases = ROOT / "cases"
    cases.mkdir(exist_ok=True)
    token = secrets.token_urlsafe(32)
    settings = Settings(
        access_token=SecretStr(token),
        data_dir=ROOT / "store",
        qdrant_url="http://qdrant:6333",
        embedding_enabled=True,
        llm_mode="ollama",
        ollama_url="http://engrag-ollama:11434",
        ollama_model_digest=config["model_digest"],
        llm_context_tokens=config["context_tokens"],
        llm_max_output_tokens=config["max_output_tokens"],
        llm_max_calls=1,
        llm_timeout_seconds=config["model_timeout_seconds"],
        rag_timeout_seconds=config["case_timeout_seconds"],
    )
    app = create_app(settings)
    with TestClient(app) as api:
        api.headers["Authorization"] = f"Bearer {token}"
        fixture_path = ROOT / "fixture.json"
        if batch == "prepare":
            wait_resource_permit(directory, "PREPARE")
            fixture = prepare_fixture(api, dataset)
            write(fixture_path, fixture)
            write(
                directory / "result.json",
                {"status": "passed", "documents": len(dataset["documents"]), "llm_requests": 0},
            )
            return
        fixture = read(fixture_path)
        for kb, kb_id in fixture["kb_ids"].items():
            active = api.get(f"/api/v1/knowledge-bases/{kb_id}/indexes/active")
            if active.json().get("generation") != fixture["generations"][kb]:
                raise RuntimeError("固定发布代变化，禁止继续评测")
        transport = RecordingTransport(httpx.AsyncHTTPTransport(retries=0, trust_env=False))
        model = OllamaChatModel(
            settings,
            httpx.AsyncClient(
                base_url=str(settings.ollama_url),
                transport=transport,
                timeout=settings.llm_timeout_seconds,
                trust_env=False,
                follow_redirects=False,
            ),
        )
        api.portal.call(app.state.chat_model.close)
        app.state.chat_model = model
        batch_identity = api.portal.call(model.identity)
        corpus = {doc["id"]: doc for doc in dataset["documents"]}
        reverse = {value: key for key, value in fixture["document_ids"].items()}
        current: dict = {}

        def checkpoint():
            if current.get("question_id"):
                exported, _ = export_records(transport.records, token)
                write(
                    cases / f"{current['question_id']}.provider-checkpoint.json",
                    {"provider": exported},
                )

        transport.on_update = checkpoint
        original_select = rag_module.select_context
        original_retrieve = RetrievalService.retrieve_locked

        def state():
            from sqlalchemy import func, select

            from engrag.modules.indexing.models import IndexBuild, IndexGeneration
            from engrag.modules.knowledge.models import Document, ImportAttempt

            with app.state.knowledge_service.db.sessions() as session:
                counts = {
                    model.__tablename__: session.scalar(select(func.count()).select_from(model))
                    for model in (Document, ImportAttempt, IndexBuild, IndexGeneration)
                }
            return {
                "counts": counts,
                "active": {
                    key: app.state.index_service.active(kb_id)
                    for key, kb_id in fixture["kb_ids"].items()
                },
            }

        before_state = state()

        def select(*args, **kwargs):
            selected, messages, size = original_select(*args, **kwargs)
            current["selected_evidence"] = [item.model_dump(mode="json") for item in selected]
            current["admission_bytes"] = size
            return selected, messages, size

        def retrieve(*args, **kwargs):
            result = original_retrieve(*args, **kwargs)
            if current.get("phase") == "rag":
                current["rag_retrieval"] = result
            return result

        executed = []
        try:
            with (
                patch.object(rag_module, "select_context", select),
                patch.object(RetrievalService, "retrieve_locked", retrieve),
            ):
                plan = "c3d" if batch == "c3d_resume" else batch
                for case_id in config["batches"][plan]:
                    path = cases / f"{case_id}.json"
                    marker = cases / f"{case_id}.started"
                    if batch == "c3d_resume" and path.exists():
                        continue
                    if marker.exists():
                        pending = cases / f"{case_id}.running.json"
                        checkpoint_path = cases / f"{case_id}.provider-checkpoint.json"
                        if (
                            batch != "c3d_resume"
                            or not pending.exists()
                            or checkpoint_path.exists()
                            or read(pending).get("phase") != "awaiting_resource_permit"
                        ):
                            raise RuntimeError("已有模型尝试或无法证明未发请求，禁止重跑")
                        write(cases / f"{case_id}.blocked-before-inference.json", read(pending))
                        with (cases / f"{case_id}.resumed-before-inference").open("x") as resumed:
                            resumed.write(datetime.now(UTC).isoformat())
                    else:
                        with marker.open("x", encoding="utf-8") as stream:
                            stream.write(datetime.now(UTC).isoformat())
                    case = next(row for row in dataset["cases"] if row["id"] == case_id)
                    current.clear()
                    current.update(
                        question_id=case_id,
                        category=case["category"],
                        knowledge_base=case["kb"],
                        query=case["query"],
                        expected_facts=rubric["required_facts"][case_id],
                        expected_evidence=case["relevant_documents"],
                        configuration_version=config["version"],
                        harness_revision=read(frozen_path).get("harness_revision", "v1"),
                        generation_id=fixture["generations"][case["kb"]]["id"],
                        result_status="failed",
                        failure_reason=None,
                        selected_evidence=[],
                        resource_samples={"batch": batch, "case": case_id},
                        started_utc=datetime.now(UTC).isoformat(),
                    )
                    current["model_identity_at_batch_start"] = batch_identity
                    transport.records.clear()
                    current["phase"] = "awaiting_resource_permit"
                    write(cases / f"{case_id}.running.json", current)
                    wait_resource_permit(directory, case_id)
                    started = time.perf_counter()
                    try:
                        kb_id = fixture["kb_ids"][case["kb"]]
                        base = f"/api/v1/knowledge-bases/{kb_id}"
                        current["phase"] = "baseline_retrieval"
                        before = time.perf_counter()
                        response = api.post(
                            base + "/retrieval",
                            json={"query": case["query"], "top_k": config["top_k"]},
                        )
                        current["baseline_retrieval_latency_ms"] = (
                            time.perf_counter() - before
                        ) * 1000
                        current["baseline_retrieval_response"] = response.json()
                        reverse = {value: key for key, value in fixture["document_ids"].items()}
                        current["retrieval_ranking"] = [
                            {
                                "rank": item["rank"],
                                "document": reverse.get(item["document_id"]),
                                "chunk_id": item["chunk_id"],
                            }
                            for item in response.json().get("evidence", [])
                        ]
                        response.raise_for_status()
                        current["phase"] = "rag"
                        write(cases / f"{case_id}.running.json", current)
                        before = time.perf_counter()
                        response = api.post(
                            base + "/rag/answers",
                            json={"query": case["query"], "top_k": config["top_k"]},
                        )
                        current["total_latency_ms"] = (time.perf_counter() - before) * 1000
                        current["api_status"], current["api_response"] = (
                            response.status_code,
                            response.json(),
                        )
                        current["actual_answer"] = response.json().get("answer")
                        current["citations"] = response.json().get("citations", [])
                        readback = True
                        for citation in current["citations"]:
                            evidence = citation["evidence"]
                            if not evidence["source_url"].startswith(base + "/revisions/"):
                                readback = False
                                continue
                            original = api.get(evidence["source_url"])
                            key = reverse.get(evidence["document_id"])
                            readback &= (
                                original.status_code == 200
                                and original.content == corpus[key]["content"].encode()
                            )
                        current["published_source_readback_valid"] = readback
                        diagnostics = response.json().get("diagnostics_ms", {})
                        current["retrieval_latency_ms"] = diagnostics.get("retrieval_ms")
                        current["generation_latency_ms"] = diagnostics.get("generation_ms")
                        current["model_info"] = response.json().get("model_info")
                        current["result_status"] = (
                            "completed" if response.status_code == 200 else "api_failed"
                        )
                        current["failure_reason"] = response.json().get("error", {}).get("code")
                    except Exception as error:
                        current["failure_reason"] = type(error).__name__
                        current["result_status"] = "harness_or_transport_failed"
                    finally:
                        provider, leaked = export_records(transport.records, token)
                        current["provider"] = provider
                        current["secret_leak_detected"] = leaked
                        raw = provider[-1].get("response") if provider else None
                        current.update(provider_fields(raw))
                        current["model_call_count"] = len(provider)
                        current["elapsed_with_baseline_ms"] = (time.perf_counter() - started) * 1000
                        current["ended_utc"] = datetime.now(UTC).isoformat()
                        current["phase"] = "finished"
                        for observation in provider:
                            sent = json.loads(observation["request"]["messages"][1]["content"])
                            expected = [
                                {"id": f"C{i}", "text": item["text"]}
                                for i, item in enumerate(current["selected_evidence"], 1)
                            ]
                            if sent["untrusted_evidence"] != expected:
                                current["failure_reason"] = "observer_context_mismatch"
                                current["result_status"] = "harness_failed"
                        actual_evidence = current.get("rag_retrieval", {}).get("evidence", [])
                        current["retrieval_sources_valid"] = all(
                            source_valid(
                                item, corpus, fixture, case["kb"], current["generation_id"]
                            )
                            for item in actual_evidence
                        )
                        current["rag_retrieval_ranking"] = [
                            {
                                "rank": item["rank"],
                                "document": reverse.get(item["document_id"]),
                                "chunk_id": item["chunk_id"],
                            }
                            for item in actual_evidence
                        ]
                        current["selected_documents"] = [
                            reverse.get(item["document_id"])
                            for item in current["selected_evidence"]
                        ]
                        current["selected_relevant"] = any(
                            key in case["relevant_documents"]
                            for key in current["selected_documents"]
                        )
                        published = [item["evidence"] for item in current.get("citations", [])]
                        current["scope_leak"] = any(
                            item["knowledge_base_id"] != kb_id
                            or corpus.get(reverse.get(item["document_id"]), {}).get("kb")
                            != case["kb"]
                            for item in actual_evidence + published
                        )
                        current["scores"] = technical_scores(current, corpus, fixture)
                        serialized = json.dumps(current, ensure_ascii=False, indent=2)
                        if token in serialized:
                            current["secret_leak_detected"] = True
                            serialized = serialized.replace(token, "[REDACTED_ACCESS_TOKEN]")
                        path.write_text(serialized, encoding="utf-8")
                        executed.append(case_id)
                        print(
                            json.dumps(
                                {
                                    "case": case_id,
                                    "status": current["result_status"],
                                    "done_reason": current["done_reason"],
                                    "output_tokens": current["output_tokens"],
                                }
                            ),
                            flush=True,
                        )
                        if (
                            current["secret_leak_detected"]
                            or len(provider) > 1
                            or current["result_status"] == "harness_failed"
                        ):
                            raise RuntimeError("安全边界或调用预算失效，停止后续样例")
        finally:
            api.portal.call(model.close)
            after_state = state()
            write(
                directory / "result.json",
                {
                    "status": "completed_batch",
                    "executed": executed,
                    "config_version": config["version"],
                    "business_state_unchanged": before_state == after_state,
                    "before_state": before_state,
                    "after_state": after_state,
                },
            )
            if before_state != after_state:
                raise RuntimeError("问答期间业务元数据发生非预期变化")


if __name__ == "__main__":
    run(sys.argv[1])
