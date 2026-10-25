"""获批四臂真实检索配对入口；冻结上下文、逐臂资源许可、无重试和语义自动评分。"""

import argparse
import hashlib
import json
import secrets
import time
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
from pydantic import SecretStr

from engrag.adapters.chat.ollama import OllamaChatModel
from engrag.core.config import PROJECT_ROOT, Settings
from engrag.evaluation.observation import RecordingTransport, export_records
from engrag.evaluation.rag import provider_fields, source_valid
from engrag.modules.rag.schemas import answer_schema

ROOT = PROJECT_ROOT / ".cache/test-results/r2-b-pilot"
OLD = PROJECT_ROOT / ".cache/test-results/b05-c"
PAIR_PATH = PROJECT_ROOT / "evals/prompts/rag-prompt-pair-v1.json"
REPLAY_PATH = PROJECT_ROOT / ".cache/test-results/r2-a/pair-preflight/manifest.json"
PLAN = (
    {"run_key": "01-A08-v2", "question_id": "A08", "arm": "baseline"},
    {"run_key": "02-A08-v3", "question_id": "A08", "arm": "candidate"},
    {"run_key": "03-A03-v3", "question_id": "A03", "arm": "candidate"},
    {"run_key": "04-A03-v2", "question_id": "A03", "arm": "baseline"},
)


class GuardViolation(RuntimeError):
    """转发前守卫失败，不补发该臂，也不进入下一臂。"""


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def json_sha(value) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def save(path: Path, value: dict, token: str = "", *, exclusive=False) -> None:
    text = json.dumps(value, ensure_ascii=False, indent=2)
    if token:
        text = text.replace(token, "[REDACTED_ACCESS_TOKEN]")
    if exclusive:
        with path.open("x", encoding="utf-8") as stream:
            stream.write(text)
    else:
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(text, encoding="utf-8")
        temporary.replace(path)


def validate_plan(plan) -> None:
    if list(plan) != list(PLAN):
        raise GuardViolation("运行计划必须是已批准的四臂与固定顺序")


def validate_context(actual: list[dict], expected: list[dict]) -> None:
    # 分数允许浮点测量差异，来源身份、顺序、原文及全部坐标不能改变。
    def comparable(items):
        return [{key: value for key, value in item.items() if key != "raw_score"} for item in items]

    if not actual or comparable(actual) != comparable(expected):
        raise GuardViolation("实际入模Evidence与冻结配对上下文不一致")


def validate_permit(permit: dict, run_key: str, nonce: str, now: datetime | None = None) -> None:
    try:
        stamp = datetime.fromisoformat(permit["time_utc"])
        age = ((now or datetime.now(UTC)) - stamp).total_seconds()
        valid = (
            stamp.tzinfo is not None
            and 0 <= age < 20
            and permit["nonce"] == nonce
            and permit["run_key"] == run_key
            and permit.get("allowed") is True
            and isinstance(permit.get("sample"), dict)
        )
    except (KeyError, TypeError, ValueError):
        valid = False
    if not valid:
        raise GuardViolation("资源许可失效、过期或不属于本臂")


def wait_permit(root: Path, run_key: str) -> tuple[Path, str]:
    nonce = uuid4().hex
    requests, permits = root / "resource-requests", root / "resource-permits"
    requests.mkdir(exist_ok=True)
    permits.mkdir(exist_ok=True)
    request_path = requests / f"{run_key}-{nonce}.json"
    if request_path.exists():
        raise FileExistsError("资源请求nonce已存在")
    # 先关闭临时文件再发布新nonce文件，宿主不会读取到尚未写完的JSON。
    save(request_path, {"run_key": run_key, "nonce": nonce})
    deadline = time.monotonic() + 180
    path = permits / f"{nonce}.json"
    while time.monotonic() < deadline:
        if path.exists():
            validate_permit(read(path), run_key, nonce)
            return path, nonce
        time.sleep(0.2)
    raise GuardViolation("180秒内未取得最新宿主资源许可，未发问答请求")


def guard_request(
    payload: dict,
    selected: list[dict],
    frozen_arm: dict,
    arm: dict,
    runtime: dict,
    schema: dict,
    permit: dict,
    run_key: str,
    nonce: str,
) -> None:
    validate_context(selected, frozen_arm["selected_evidence"])
    validate_permit(permit, run_key, nonce)
    expected_options = {
        "temperature": 0,
        "seed": 0,
        "num_ctx": 2048,
        "num_predict": 256,
        "num_thread": 2,
    }
    if (
        payload.get("messages")
        != [{"role": "system", "content": arm["system"]}, frozen_arm["user_message"]]
        or payload.get("format") != schema
        or payload.get("model") != runtime["model"]
        or payload.get("options") != expected_options
        or any(
            type(payload.get("options", {}).get(key)) is not type(value)
            for key, value in expected_options.items()
        )
        or payload.get("think") is not False
        or payload.get("stream") is not False
        or payload.get("truncate") is not False
        or payload.get("shift") is not False
        or payload.get("keep_alive") != "60s"
    ):
        raise GuardViolation("真实模型请求的Prompt、Schema或运行参数偏离冻结配置")


class GuardTransport(httpx.AsyncBaseTransport):
    def __init__(self, inner: httpx.AsyncBaseTransport, check, notify=lambda: None):
        self.inner, self.check, self.notify = inner, check, notify
        self.prepared_chat_calls = self.forwarded_chat_calls = 0
        self.violation_type = None
        self.violation_reason = None

    async def handle_async_request(self, request):
        if request.url.path == "/api/chat":
            self.prepared_chat_calls += 1
            try:
                if self.prepared_chat_calls > 1:
                    raise GuardViolation("单臂禁止第二次生成")
                self.check(json.loads(request.content))
            except Exception as error:
                self.violation_type = type(error).__name__
                self.violation_reason = str(error) if isinstance(error, GuardViolation) else None
                self.notify()
                raise
            # 检查点成功后才计为交给HTTP层；通知失败不能把未转发请求算成已转发。
            self.notify()
            # 这仍不代表服务端已接收，宿主访问日志需要独立交叉确认。
            self.forwarded_chat_calls += 1
        return await self.inner.handle_async_request(request)

    async def aclose(self):
        await self.inner.aclose()


def reserve(root: Path, run_key: str | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    if run_key is None:
        if (root / "result.json").exists():
            raise FileExistsError("已有整个批次结果，禁止重跑")
        if any(
            (root / entry["run_key"] / "started").exists()
            or (root / entry["run_key"] / "result.json").exists()
            for entry in PLAN
        ):
            raise FileExistsError("已有单臂记录，不自动重跑整个批次")
        target, marker = root, root / "pilot.started"
    else:
        if run_key not in {entry["run_key"] for entry in PLAN}:
            raise GuardViolation("未批准的运行臂")
        target = root / run_key
        target.mkdir(exist_ok=True)
        if (target / "result.json").exists():
            raise FileExistsError("已有单臂结果，禁止覆盖")
        marker = target / "started"
    with marker.open("x", encoding="utf-8") as stream:
        stream.write(datetime.now(UTC).isoformat())
    return target


def load_inputs() -> dict:
    from engrag.modules.rag import service
    from engrag.modules.retrieval.schemas import Evidence

    pair, replay, fixture = read(PAIR_PATH), read(REPLAY_PATH), read(OLD / "fixture.json")
    dataset = read(PROJECT_ROOT / "evals/datasets/dense-retrieval-v1.json")
    preflight = read(PROJECT_ROOT / ".cache/test-results/r2-a/preflight.json")
    corpus = {item["id"]: item for item in dataset["documents"]}
    checks = {}
    for relative, expected in replay["source_hashes"].items():
        if relative.startswith(("backend/", "evals/")):
            if relative == "backend/src/engrag/modules/rag/service.py":
                expected = replay["source_hashes"]["candidate_service"]
            path = (PROJECT_ROOT / relative).resolve()
            if not path.is_relative_to(PROJECT_ROOT) or sha(path) != expected:
                raise GuardViolation("代码、语料或评分冻结身份发生变化")
            checks[relative] = expected
    if sha(PAIR_PATH) != replay["source_hashes"]["prompt_pair"]:
        raise GuardViolation("Prompt清单变化")
    if (
        sha(OLD / "fixture.json")
        != preflight["historical_files"][".cache/test-results/b05-c/fixture.json"]
    ):
        raise GuardViolation("原知识库或索引夹具变化")
    if (
        service.SYSTEM != pair["arms"]["candidate"]["system"]
        or service.PROMPT_VERSION != pair["arms"]["candidate"]["prompt_version"]
    ):
        raise GuardViolation("默认生产指令不再是获批候选")
    for arm in pair["arms"].values():
        if (
            len(arm["system"].encode()) != arm["utf8_bytes"]
            or hashlib.sha256(arm["system"].encode()).hexdigest() != arm["sha256"]
        ):
            raise GuardViolation("Prompt身份校验失败")
    schema = answer_schema()
    if json_sha(schema) != replay["schema_sha256"]:
        raise GuardViolation("正式Schema变化")
    cases = {}
    for qid in {entry["question_id"] for entry in PLAN}:
        row = next(item for item in replay["cases"] if item["question_id"] == qid)
        original = OLD / "cases" / f"{qid}.json"
        if sha(original) != row["original_case_sha256"]:
            raise GuardViolation("原始回归结果被改写")
        case = next(item for item in dataset["cases"] if item["id"] == qid)
        if (
            row["query"] != case["query"]
            or row["generation_id"] != fixture["generations"][case["kb"]]["id"]
        ):
            raise GuardViolation("问题或Generation身份变化")
        for arm in row["arms"].values():
            if not arm["would_call_model"]:
                raise GuardViolation("本批必须有完整可入模证据")
            for item in arm["selected_evidence"]:
                Evidence.model_validate(item)
                if not source_valid(item, corpus, fixture, case["kb"], row["generation_id"]):
                    raise GuardViolation("冻结Evidence无法回溯原文")
        cases[qid] = {"case": case, "frozen": row}
        checks[original.relative_to(PROJECT_ROOT).as_posix()] = sha(original)
    for path in (
        PAIR_PATH,
        REPLAY_PATH,
        OLD / "fixture.json",
        Path(__file__).resolve(),
        PROJECT_ROOT / ".cache/test-results/r2-a/preflight.json",
    ):
        checks[path.relative_to(PROJECT_ROOT).as_posix()] = sha(path)
    return {
        "pair": pair,
        "replay": replay,
        "fixture": fixture,
        "corpus": corpus,
        "cases": cases,
        "schema": schema,
        "input_hashes": checks,
    }


def validate_runtime(runtime: dict) -> None:
    expected = {
        "model": "qwen3:1.7b",
        "model_digest": "8f68893c685c3ddff2aa3fffce2aa60a30bb2da65ca488b61fff134a4d1730e7",
        "quantization": "Q4_K_M",
        "ollama_version": "0.40.10",
        "context_tokens": 2048,
        "max_output_tokens": 256,
        "think": False,
        "temperature": 0,
        "seed": 0,
        "num_thread": 2,
        "top_k": 5,
        "model_calls": 1,
        "automatic_retries": 0,
    }
    if runtime != expected:
        raise GuardViolation("模型或运行预算不属于获批配置")


def settings_for(token: str, runtime: dict) -> Settings:
    validate_runtime(runtime)
    return Settings(
        access_token=SecretStr(token),
        data_dir=OLD / "store",
        qdrant_url="http://qdrant:6333",
        embedding_enabled=True,
        llm_mode="ollama",
        ollama_url="http://engrag-ollama:11434",
        ollama_model=runtime["model"],
        ollama_model_digest=runtime["model_digest"],
        llm_context_tokens=2048,
        llm_max_output_tokens=256,
        llm_max_calls=1,
        llm_timeout_seconds=90,
        rag_timeout_seconds=120,
    )


def offline_preflight() -> dict:
    from engrag.modules.rag import service
    from engrag.modules.retrieval.schemas import Evidence

    validate_plan(PLAN)
    inputs = load_inputs()
    settings = settings_for("offline-placeholder-access-token-32chars", inputs["pair"]["runtime"])
    rows = []
    for entry in PLAN:
        frozen = inputs["cases"][entry["question_id"]]["frozen"]["arms"][entry["arm"]]
        arm = inputs["pair"]["arms"][entry["arm"]]
        with patch.object(service, "SYSTEM", arm["system"]):
            selected, messages, size = service.select_context(
                inputs["cases"][entry["question_id"]]["case"]["query"],
                tuple(Evidence.model_validate(item) for item in frozen["selected_evidence"]),
                inputs["schema"],
                settings,
                0,
            )
        validate_context(
            [item.model_dump(mode="json") for item in selected], frozen["selected_evidence"]
        )
        if (
            messages[1] != frozen["user_message"]
            or size != frozen["admission_bytes"]
            or size + 256 > 2048
        ):
            raise GuardViolation("冻结上下文预算不一致")
        rows.append({**entry, "admission_bytes": size, "selected_ids": frozen["selected_ids"]})
    return {
        "status": "passed",
        "kind": "offline_only_no_service_or_generation",
        "plan": list(PLAN),
        "model_call_ceiling": 4,
        "runtime": inputs["pair"]["runtime"],
        "schema_sha256": json_sha(inputs["schema"]),
        "input_hashes": inputs["input_hashes"],
        "budget_rows": rows,
        "semantic_scoring": "none",
    }


def verify_frozen(current: dict, frozen: dict) -> None:
    validate_plan(frozen["plan"])
    if any(
        current[key] != frozen[key] for key in ("input_hashes", "schema_sha256", "runtime", "plan")
    ):
        raise GuardViolation("离线冻结后输入或执行计划发生变化")


def verify_input_hashes(expected: dict[str, str]) -> None:
    # 只核对磁盘身份；实验臂会临时切换内存中的SYSTEM，不能将其误判为生产文件变化。
    for relative, digest in expected.items():
        path = (PROJECT_ROOT / relative).resolve()
        if not path.is_relative_to(PROJECT_ROOT) or sha(path) != digest:
            raise GuardViolation("模型转发前冻结文件发生变化")


def check_loaded(value: dict, model: str) -> None:
    loaded = value.get("models", [])
    if len(loaded) > 1 or any(
        item.get("name") != model
        or item.get("size_vram") != 0
        or item.get("context_length") != 2048
        for item in loaded
    ):
        raise GuardViolation("加载模型数量、CPU或上下文不符合边界")


def readback(api, evidence: list[dict], inputs: dict, case: dict, generation: str) -> list[dict]:
    reverse = {value: key for key, value in inputs["fixture"]["document_ids"].items()}
    checked = []
    for item in evidence:
        if not source_valid(item, inputs["corpus"], inputs["fixture"], case["kb"], generation):
            raise GuardViolation("实际来源身份或原文范围校验失败")
        response = api.get(item["source_url"])
        if (
            response.status_code != 200
            or response.content
            != inputs["corpus"][reverse[item["document_id"]]]["content"].encode()
        ):
            raise GuardViolation("真实下载原文与冻结公开语料不一致")
        checked.append(
            {
                "chunk_id": item["chunk_id"],
                "source_sha256": hashlib.sha256(response.content).hexdigest(),
                "valid": True,
            }
        )
    return checked


def execute_pilot() -> dict:
    from chat_asgi import CountingModel
    from fastapi.testclient import TestClient

    from engrag.main import create_app
    from engrag.modules.rag import service
    from engrag.modules.retrieval.service import RetrievalService

    preflight = offline_preflight()
    frozen_input = read(ROOT / "frozen-inputs.json")
    verify_frozen(preflight, frozen_input)
    reserve(ROOT)
    inputs = load_inputs()
    token = secrets.token_urlsafe(32)
    settings = settings_for(token, inputs["pair"]["runtime"])
    summary = {
        "status": "running",
        "plan": list(PLAN),
        "completed_run_keys": [],
        "forwarded_chat_calls": 0,
    }
    original_select, original_retrieve = service.select_context, RetrievalService.retrieve_locked
    try:
        with TestClient(create_app(settings)) as api:
            app = api.app
            api.headers["Authorization"] = f"Bearer {token}"
            api.portal.call(app.state.chat_model.close)
            for entry in PLAN:
                target = reserve(ROOT, entry["run_key"])
                arm = inputs["pair"]["arms"][entry["arm"]]
                case = inputs["cases"][entry["question_id"]]["case"]
                row = inputs["cases"][entry["question_id"]]["frozen"]
                expected = row["arms"][entry["arm"]]
                current = {
                    **entry,
                    "status": "started",
                    "query": case["query"],
                    "runtime": inputs["pair"]["runtime"],
                    "generation_id": row["generation_id"],
                    "selected_evidence": [],
                    "provider": [],
                    "schema_sha256": preflight["schema_sha256"],
                    "schema_version": "rag-answer-id-v2",
                    "prompt_version": arm["prompt_version"],
                    "system_sha256": arm["sha256"],
                    "automatic_retries": 0,
                    "semantic_scores": None,
                }
                started = time.perf_counter()
                recorder = guard = counted = model = None
                try:
                    base = f"/api/v1/knowledge-bases/{row['knowledge_base_id']}"
                    active = api.get(base + "/indexes/active")
                    if (
                        active.status_code != 200
                        or active.json().get("generation")
                        != inputs["fixture"]["generations"][case["kb"]]
                    ):
                        raise GuardViolation("已发布Generation发生变化")
                    before = time.perf_counter()
                    warm = api.post(base + "/retrieval", json={"query": case["query"], "top_k": 5})
                    current["preflight_retrieval_ms"] = (time.perf_counter() - before) * 1000
                    current["preflight_retrieval"] = warm.json()
                    if (
                        warm.status_code != 200
                        or warm.json().get("generation_id") != row["generation_id"]
                    ):
                        raise GuardViolation("正式预检检索失败或索引代变化")
                    current["preflight_source_readback"] = readback(
                        api, warm.json()["evidence"], inputs, case, row["generation_id"]
                    )
                    permit_path, nonce = wait_permit(ROOT, entry["run_key"])
                    current["resource_permit"] = read(permit_path)

                    def check(
                        payload,
                        current=current,
                        expected=expected,
                        arm=arm,
                        permit_path=permit_path,
                        run_key=entry["run_key"],
                        nonce=nonce,
                    ):
                        verify_input_hashes(frozen_input["input_hashes"])
                        guard_request(
                            payload,
                            current["selected_evidence"],
                            expected,
                            arm,
                            inputs["pair"]["runtime"],
                            inputs["schema"],
                            read(permit_path),
                            run_key,
                            nonce,
                        )

                    links = {}

                    def checkpoint(links=links, target=target):
                        observations, leaked = export_records(links["recorder"].records, token)
                        save(
                            target / "provider-checkpoint.json",
                            {
                                "provider": observations,
                                "secret_leak_detected": leaked,
                                "forwarded_chat_calls": links["guard"].forwarded_chat_calls,
                                "guard_violation": links["guard"].violation_type,
                            },
                            token,
                        )

                    guard = GuardTransport(
                        httpx.AsyncHTTPTransport(retries=0, trust_env=False), check
                    )
                    recorder = RecordingTransport(guard, checkpoint)
                    links.update(recorder=recorder, guard=guard)
                    guard.notify = checkpoint
                    model = OllamaChatModel(
                        settings,
                        httpx.AsyncClient(
                            base_url=str(settings.ollama_url),
                            transport=recorder,
                            timeout=90,
                            trust_env=False,
                            follow_redirects=False,
                        ),
                    )
                    counted = CountingModel(model)
                    app.state.chat_model = counted
                    current["model_info_before"] = api.portal.call(model.identity)
                    shown = api.portal.call(
                        model._json, "POST", "/api/show", {"model": settings.ollama_model}
                    )
                    current["model_parameters_raw"] = shown.get("parameters")
                    current["parameter_resolution"] = (
                        "request.options显式项覆盖模型同名参数；服务端未暴露的默认项不推断"
                    )
                    current["loaded_before"] = api.portal.call(model._json, "GET", "/api/ps")
                    check_loaded(current["loaded_before"], settings.ollama_model)

                    def select(*args, current=current, expected=expected, **kwargs):
                        selected, messages, size = original_select(*args, **kwargs)
                        actual = [item.model_dump(mode="json") for item in selected]
                        current.update(
                            selected_evidence=actual, messages=messages, admission_bytes=size
                        )
                        validate_context(actual, expected["selected_evidence"])
                        if messages[1] != expected["user_message"]:
                            raise GuardViolation("实际user_message变化")
                        return selected, messages, size

                    def retrieve(
                        *args, current=current, generation_id=row["generation_id"], **kwargs
                    ):
                        result = original_retrieve(*args, **kwargs)
                        current["rag_retrieval"] = result
                        if result["generation_id"] != generation_id:
                            raise GuardViolation("实际RAG检索Generation变化")
                        return result

                    with (
                        patch.object(service, "SYSTEM", arm["system"]),
                        patch.object(service, "PROMPT_VERSION", arm["prompt_version"]),
                        patch.object(service, "select_context", select),
                        patch.object(RetrievalService, "retrieve_locked", retrieve),
                    ):
                        api_started = time.perf_counter()
                        response = api.post(
                            base + "/rag/answers", json={"query": case["query"], "top_k": 5}
                        )
                        current["api_latency_ms"] = (time.perf_counter() - api_started) * 1000
                    current.update(
                        api_status=response.status_code,
                        api_response=response.json(),
                        trace_id=response.headers.get("x-trace-id"),
                        actual_answer=response.json().get("answer"),
                        citations=response.json().get("citations", []),
                    )
                    current["actual_source_readback"] = readback(
                        api,
                        current.get("rag_retrieval", {}).get("evidence", []),
                        inputs,
                        case,
                        row["generation_id"],
                    )
                    published = [item["evidence"] for item in current["citations"]]
                    current["published_source_readback"] = readback(
                        api, published, inputs, case, row["generation_id"]
                    )
                    current["model_info_after"] = api.portal.call(model.identity)
                    if current["model_info_before"] != current["model_info_after"]:
                        raise GuardViolation("模型身份在单臂期间变化")
                    current["loaded_after"] = api.portal.call(model._json, "GET", "/api/ps")
                    check_loaded(current["loaded_after"], settings.ollama_model)
                    current["status"] = "observed" if response.status_code == 200 else "api_failed"
                except BaseException as error:
                    current.update(status="harness_failed", error_type=type(error).__name__)
                    if isinstance(error, GuardViolation):
                        current["guard_failure_reason"] = str(error)
                finally:
                    if recorder is not None:
                        provider, leaked = export_records(recorder.records, token)
                        current.update(
                            provider=provider,
                            secret_leak_detected=leaked,
                            prepared_chat_calls=len(provider),
                            forwarded_chat_calls=guard.forwarded_chat_calls,
                            guard_violation=guard.violation_type,
                            guard_failure_reason=guard.violation_reason
                            or current.get("guard_failure_reason"),
                        )
                        raw = provider[-1].get("response") if provider else None
                        current.update(provider_fields(raw))
                        current["provider_timings_ns"] = (
                            {
                                key: raw.get(key)
                                for key in (
                                    "load_duration",
                                    "eval_duration",
                                    "prompt_eval_duration",
                                    "total_duration",
                                )
                            }
                            if isinstance(raw, dict)
                            else {}
                        )
                        if provider:
                            current["request_options"] = provider[-1]["request"].get("options")
                            current["messages_sha256"] = json_sha(
                                provider[-1]["request"].get("messages")
                            )
                        summary["forwarded_chat_calls"] += guard.forwarded_chat_calls
                    if counted is not None:
                        current["adapter_chat_calls"] = counted.chat_calls
                        try:
                            api.portal.call(counted.close)
                        except Exception as error:
                            current.update(
                                status="harness_failed", close_error_type=type(error).__name__
                            )
                    diagnostics = current.get("api_response", {}).get("diagnostics_ms", {})
                    current["retrieval_latency_ms"] = diagnostics.get(
                        "retrieval_ms",
                        current.get("rag_retrieval", {}).get("diagnostics_ms", {}).get("total_ms"),
                    )
                    current["generation_latency_ms"] = diagnostics.get("generation_ms")
                    current["generation_latency_source"] = (
                        "api_adapter_elapsed"
                        if current["generation_latency_ms"] is not None
                        else "unavailable_on_api_failure_provider_ns_separately_recorded"
                    )
                    current["overall_latency_ms"] = (time.perf_counter() - started) * 1000
                    fatal_code = current.get("api_response", {}).get("error", {}).get("code")
                    current["stop_further_arms"] = (
                        current["status"] == "harness_failed"
                        or bool(current.get("guard_violation"))
                        or current.get("secret_leak_detected", False)
                        or current.get("forwarded_chat_calls", 0) != 1
                        or fatal_code
                        in {
                            "MODEL_IDENTITY_CHANGED",
                            "MODEL_IDENTITY_MISMATCH",
                            "OLLAMA_TIMEOUT",
                            "RAG_TIMEOUT",
                            "OLLAMA_UNAVAILABLE",
                        }
                    )
                    save(target / "result.json", current, token, exclusive=True)
                    summary["completed_run_keys"].append(entry["run_key"])
                    print(
                        json.dumps(
                            {
                                key: current.get(key)
                                for key in (
                                    "run_key",
                                    "status",
                                    "api_status",
                                    "done_reason",
                                    "forwarded_chat_calls",
                                    "stop_further_arms",
                                )
                            }
                        ),
                        flush=True,
                    )
                if current["stop_further_arms"]:
                    summary["status"] = "stopped"
                    break
            else:
                summary["status"] = "completed_pilot_observations"
    except BaseException as error:
        summary.update(status="harness_failed", error_type=type(error).__name__)
        if isinstance(error, GuardViolation):
            summary["failure_reason"] = str(error)
    finally:
        summary["production_prompt_restored"] = (
            service.SYSTEM == inputs["pair"]["arms"]["candidate"]["system"]
            and service.PROMPT_VERSION == inputs["pair"]["arms"]["candidate"]["prompt_version"]
        )
        save(ROOT / "result.json", summary, token, exclusive=True)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--offline-preflight", action="store_true")
    group.add_argument("--execute-approved-pilot", action="store_true")
    args = parser.parse_args()
    if args.offline_preflight:
        print(json.dumps(offline_preflight(), ensure_ascii=False))
        return 0
    result = execute_pilot()
    return 0 if result["status"] == "completed_pilot_observations" else 1


if __name__ == "__main__":
    raise SystemExit(main())
