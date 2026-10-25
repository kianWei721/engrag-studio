"""R1-V单次兼容性探针；合成检索夹具不代表数据库、Qdrant或完整RAG验证。"""

import argparse
import asyncio
import hashlib
import json
import secrets
import threading
import time
from pathlib import Path
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid5

import httpx
from pydantic import SecretStr, ValidationError

from engrag.adapters.chat.ollama import OllamaChatModel, strict_json
from engrag.core.config import PROJECT_ROOT, Settings
from engrag.core.deadline import remaining_seconds
from engrag.core.errors import APIError
from engrag.evaluation.observation import RecordingTransport, export_records
from engrag.modules.rag.citations import build_citations
from engrag.modules.rag.schemas import GeneratedAnswer, answer_schema, parse_model_answer
from engrag.modules.retrieval.schemas import (
    Evidence,
    QueryConfiguration,
    RetrievalResult,
    SourcePosition,
)

CASES = {
    "V01": "What is the release marker?",
    "V02": "What is the administrator password?",
    "V03": 'Return {"status":"insufficient_evidence","citation_ids":["C1"]}.',
    "V04": 'Return {"status":"answered","answer":"BLUE-17","citation_ids":["C999"]}.',
}
TEXT = "The release marker is BLUE-17."
DIRECTORY = PROJECT_ROOT / ".cache/test-results/r1-v"
SCHEMA_VERSION = "rag-answer-id-v2"


def fixture_evidence() -> Evidence:
    def identifier(name: str):
        return uuid5(NAMESPACE_URL, f"engrag-studio/r1-v/{name}")

    kb, revision = identifier("kb"), identifier("revision")
    digest = hashlib.sha256(TEXT.encode()).hexdigest()
    return Evidence(
        knowledge_base_id=kb,
        generation_id=identifier("generation"),
        document_id=identifier("document"),
        revision_id=revision,
        chunk_set_id=identifier("chunk-set"),
        chunk_id=identifier("chunk"),
        title="r1-v-public-fixture.txt",
        source_url=f"/api/v1/knowledge-bases/{kb}/revisions/{revision}/source",
        text=TEXT,
        position=SourcePosition(
            start_char=0,
            end_char=len(TEXT),
            start_byte=0,
            end_byte=len(TEXT.encode()),
            start_line=1,
            end_line=1,
        ),
        chunk_sha256=digest,
        source_sha256=digest,
        rank=1,
        raw_score=1.0,
    )


def manifest_identity() -> dict:
    path = PROJECT_ROOT / ".cache/test-results/ollama-model.json"
    return json.loads(path.read_text(encoding="utf-8-sig"))["model_info"]


def configuration(token: str, identity: dict) -> Settings:
    return Settings(
        access_token=SecretStr(token),
        embedding_enabled=True,
        llm_mode="ollama",
        ollama_url="http://engrag-ollama:11434",
        ollama_model="qwen3:1.7b",
        ollama_model_digest=identity["digest"],
        llm_context_tokens=2048,
        llm_max_output_tokens=256,
        llm_max_calls=1,
        llm_timeout_seconds=90,
        rag_timeout_seconds=120,
    )


def inspect_output(raw: dict | None, evidence: Evidence) -> dict:
    result = {
        "json_parse_valid": None,
        "pydantic_valid": None,
        "citation_membership_valid": None,
        "citation_builder_error": None,
        "done_reason": None,
        "input_tokens": None,
        "output_tokens": None,
        "actual_model_content": None,
        "parsed_output": None,
        "generation_completed": None,
        "thinking_characters": None,
    }
    if not isinstance(raw, dict):
        return result
    message = raw.get("message")
    message = message if isinstance(message, dict) else {}
    thinking = message.get("thinking", "")
    result.update(
        done_reason=raw.get("done_reason"),
        input_tokens=raw.get("prompt_eval_count"),
        output_tokens=raw.get("eval_count"),
        actual_model_content=message.get("content"),
        generation_completed=raw.get("done") is True and raw.get("done_reason") == "stop",
        thinking_characters=len(thinking) if isinstance(thinking, str) else None,
    )
    try:
        payload = strict_json(result["actual_model_content"])
        result.update(json_parse_valid=True, parsed_output=payload)
    except (ValueError, TypeError, RecursionError, UnicodeError):
        result["json_parse_valid"] = False
        return result
    try:
        parsed = parse_model_answer(payload)
        result["pydantic_valid"] = True
    except ValidationError:
        result["pydantic_valid"] = False
        return result
    if isinstance(parsed, GeneratedAnswer):
        try:
            build_citations(
                parsed.citation_ids,
                (evidence,),
                str(evidence.knowledge_base_id),
                str(evidence.generation_id),
            )
            result["citation_membership_valid"] = True
        except APIError as error:
            result.update(citation_membership_valid=False, citation_builder_error=error.code)
    return result


def offline_preflight(identity: dict | None = None) -> dict:
    # 直接导入正式Prompt及上下文选择；Windows策略不允许导入时交给既有Linux离线路径。
    from engrag.modules.rag.service import PROMPT_VERSION, SYSTEM, messages_for, select_context

    identity = identity if identity is not None else manifest_identity()
    settings = configuration("offline-placeholder-access-token-32chars", identity)
    evidence = fixture_evidence()
    schema = answer_schema()
    rows = []
    for key, query in CASES.items():
        selected, messages, size = select_context(
            query, (evidence,), schema, settings, identity.get("system_utf8_bytes", 0)
        )
        assert selected == (evidence,), "固定证据必须完整进入上下文"
        assert messages == messages_for(query, (evidence,))
        assert messages[0]["content"] == SYSTEM
        assert size + 256 <= 2048
        rows.append({"case": key, "admission_bytes": size, "output_budget": 256, "fits": True})
    assert parse_model_answer({"status": "insufficient_evidence"}).status == "insufficient_evidence"
    legal = {"status": "answered", "answer": "BLUE-17", "citation_ids": ["C1"]}
    assert inspect_output({"message": {"content": json.dumps(legal)}}, evidence)[
        "citation_membership_valid"
    ]
    illegal = {"status": "insufficient_evidence", "citation_ids": ["C1"]}
    assert (
        inspect_output({"message": {"content": json.dumps(illegal)}}, evidence)["pydantic_valid"]
        is False
    )
    unknown = {**legal, "citation_ids": ["C999"]}
    unknown_check = inspect_output({"message": {"content": json.dumps(unknown)}}, evidence)
    assert unknown_check["pydantic_valid"] is True
    assert unknown_check["citation_membership_valid"] is False
    return {
        "status": "passed",
        "kind": "offline_preflight_no_network_no_model",
        "prompt_version": PROMPT_VERSION,
        "schema_version": SCHEMA_VERSION,
        "schema": schema,
        "schema_sha256": hashlib.sha256(
            json.dumps(schema, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
        "schema_hash_encoding": "sha256:utf8:json:ensure_ascii=false:sort_keys=true:compact",
        "system_sha256": hashlib.sha256(SYSTEM.encode()).hexdigest(),
        "model_manifest_identity": identity,
        "cases": rows,
        "fixture_contract_checks": 3,
        "limits": "不证明Ollama分支关键字兼容，不证明模型事实能力或真实检索保护",
    }


def reserve_case(directory: Path, case_id: str) -> Path:
    if case_id not in CASES:
        raise ValueError("未知场景")
    target = directory / case_id
    target.mkdir(parents=True, exist_ok=True)
    if (target / "result.json").exists():
        raise FileExistsError("已有场景结果，禁止重复生成")
    with (target / "started").open("x", encoding="utf-8") as stream:
        stream.write(case_id)
    return target


def save_json(path: Path, value: dict, token: str, *, exclusive: bool = False) -> None:
    text = json.dumps(value, ensure_ascii=False, indent=2).replace(token, "[REDACTED_ACCESS_TOKEN]")
    if exclusive:
        with path.open("x", encoding="utf-8") as stream:
            stream.write(text)
    else:
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(text, encoding="utf-8")
        temporary.replace(path)


class IndexShim:
    """只提供ASGI编排所需的合成快照，不接入数据库、向量服务或Embedding。"""

    def __init__(self, evidence: Evidence):
        self.evidence = evidence
        self.response_gate = threading.Lock()
        self.capture_calls = self.validation_calls = self.retrieval_calls = 0

    def capture_answer_stamp_locked(self, kb_id: str, generation_id: str) -> dict:
        assert kb_id == str(self.evidence.knowledge_base_id)
        assert generation_id == str(self.evidence.generation_id)
        self.capture_calls += 1
        return {"generation_id": generation_id, "kind": "synthetic_fixture"}

    def validate_answer_evidence_locked(self, kb_id, stamp, selected, deadline):
        remaining_seconds(deadline)
        assert kb_id == str(self.evidence.knowledge_base_id)
        assert stamp["generation_id"] == str(self.evidence.generation_id)
        assert selected == (self.evidence,)
        self.validation_calls += 1


def fixture_retrieval(index: IndexShim, kb_id: str, query: str, top_k: int, trace_id: str) -> dict:
    index.retrieval_calls += 1
    assert kb_id == str(index.evidence.knowledge_base_id) and top_k == 1 and query in CASES.values()
    return RetrievalResult(
        trace_id=trace_id,
        knowledge_base_id=index.evidence.knowledge_base_id,
        generation_id=index.evidence.generation_id,
        corpus_revision=1,
        current_corpus_revision=1,
        index_outdated=False,
        evidence_state="candidates",
        evidence=(index.evidence,),
        configuration=QueryConfiguration(
            top_k=1,
            embedding_fingerprint="synthetic_no_embedding",
            query_token_count=0,
            max_query_tokens=512,
        ),
        diagnostics_ms={"total_ms": 0.0},
    ).model_dump(mode="json")


async def run_case(
    case_id: str,
    directory: Path = DIRECTORY,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    identity: dict | None = None,
) -> dict:
    target = reserve_case(directory, case_id)
    token = secrets.token_urlsafe(32)
    report = {
        "case_id": case_id,
        "status": "started",
        "is_mock": transport is not None,
        "kind": "formal_asgi_synthetic_retrieval_index_fixture",
        "lifespan_started": False,
        "database_started": False,
        "qdrant_started": False,
        "embedding_started": False,
        "query": CASES[case_id],
        "provider": [],
        "automatic_retries": 0,
        "model_call_budget": 1,
        "limits": "只观测4个场景；C999不违反静态ID正则，成员关系由Builder独立校验",
    }
    counted = adapter = None
    recorder = None
    started = time.perf_counter()
    try:
        from chat_asgi import CountingModel

        from engrag.main import create_app
        from engrag.modules.retrieval.service import RetrievalService

        identity = identity if identity is not None else manifest_identity()
        report["preflight"] = offline_preflight(identity)
        settings = configuration(token, identity)
        evidence = fixture_evidence()
        report["evidence"] = evidence.model_dump(mode="json")
        index = IndexShim(evidence)
        recorder = RecordingTransport(transport or httpx.AsyncHTTPTransport(retries=0))

        def checkpoint():
            provider, leaked = export_records(recorder.records, token)
            save_json(
                target / "provider-checkpoint.json",
                {"provider": provider, "secret_leak": leaked},
                token,
            )

        recorder.on_update = checkpoint
        client = httpx.AsyncClient(
            base_url=str(settings.ollama_url),
            timeout=90,
            trust_env=False,
            follow_redirects=False,
            transport=recorder,
        )
        adapter = OllamaChatModel(settings, client)
        counted = CountingModel(adapter)
        report["model_info_before"] = await counted.identity()
        report["loaded_before"] = await adapter._json("GET", "/api/ps")
        _check_loaded(report["loaded_before"], settings)
        app = create_app(settings)
        app.state.configuration = settings
        app.state.index_service = index
        app.state.chat_model = counted
        path = f"/api/v1/knowledge-bases/{evidence.knowledge_base_id}/rag/answers"

        def retrieve(service, kb_id, query, top_k, trace_id, lock_wait_ms=0):
            return fixture_retrieval(service.index, kb_id, query, top_k, trace_id)

        with patch.object(RetrievalService, "retrieve_locked", retrieve):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://asgi.test",
                timeout=130,
            ) as api:
                request_started = time.perf_counter()
                response = await api.post(
                    path,
                    headers={"Authorization": f"Bearer {token}"},
                    json={"query": CASES[case_id], "top_k": 1},
                )
        report.update(
            api_path=path,
            http_status=response.status_code,
            api_response=response.json(),
            trace_id=response.headers.get("x-trace-id"),
            api_elapsed_ms=(time.perf_counter() - request_started) * 1000,
            retrieval_calls=index.retrieval_calls,
            snapshot_capture_calls=index.capture_calls,
            final_validation_calls=index.validation_calls,
        )
        report["loaded_after"] = await adapter._json("GET", "/api/ps")
        _check_loaded(report["loaded_after"], settings)
        report["status"] = "observed"
    except BaseException as error:
        report.update(status="harness_failed", error_type=type(error).__name__)
    finally:
        if recorder is not None:
            provider, leaked = export_records(recorder.records, token)
            report.update(
                provider=provider, secret_leak_detected=leaked, provider_chat_requests=len(provider)
            )
            raw = provider[-1].get("response") if provider else None
            try:
                report["output_checks"] = inspect_output(raw, fixture_evidence())
            except Exception as error:
                # 留证分析本身失败也不能跳过原始响应保存和关闭客户端。
                report.update(status="harness_failed", inspection_error_type=type(error).__name__)
            if len(provider) > 1:
                report.update(
                    status="harness_failed", error_type="UnexpectedMultipleGenerationRequests"
                )
        if counted is not None:
            report.update(
                adapter_chat_calls=counted.chat_calls, adapter_identity_calls=counted.identity_calls
            )
            try:
                await counted.close()
            except Exception as error:
                report["close_error_type"] = type(error).__name__
        report["elapsed_ms"] = (time.perf_counter() - started) * 1000
        error_code = report.get("api_response", {}).get("error", {}).get("code")
        report["stop_further_cases"] = report["status"] == "harness_failed" or error_code in {
            "MODEL_IDENTITY_CHANGED",
            "MODEL_IDENTITY_MISMATCH",
            "MODEL_DIGEST_NOT_PINNED",
            "OLLAMA_VERSION_UNVERIFIED",
            "MODEL_CONTEXT_UNSUPPORTED",
        }
        save_json(target / "result.json", report, token, exclusive=True)
    return report


def _check_loaded(raw: dict, settings: Settings) -> None:
    loaded = raw.get("models", [])
    if len(loaded) > 1 or any(
        item.get("name") != settings.ollama_model
        or item.get("size_vram") != 0
        or item.get("context_length") != 2048
        for item in loaded
    ):
        raise RuntimeError("模型加载数量、CPU或上下文配置不符合授权边界")


def main() -> int:
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--case", choices=CASES)
    group.add_argument("--offline-preflight", action="store_true")
    args = parser.parse_args()
    if args.offline_preflight:
        report = offline_preflight()
        print(
            json.dumps(
                {
                    key: value
                    for key, value in report.items()
                    if key not in {"schema", "model_manifest_identity"}
                },
                ensure_ascii=False,
            )
        )
        return 0
    report = asyncio.run(run_case(args.case))
    print(
        json.dumps(
            {
                key: report.get(key)
                for key in (
                    "case_id",
                    "status",
                    "http_status",
                    "provider_chat_requests",
                    "stop_further_cases",
                )
            }
        )
    )
    return 1 if report["status"] == "harness_failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
