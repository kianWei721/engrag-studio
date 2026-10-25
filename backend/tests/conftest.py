"""区分离线测试与明确启用的真实服务测试。"""

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-history-audits",
        action="store_true",
        default=False,
        help="显式只读审计本地历史原件或重演旧工作区预检；缺少原件时失败",
    )
    parser.addoption(
        "--run-llm",
        action="store_true",
        default=False,
        help="显式连接已准备的真实Ollama，失败不自动跳过",
    )
    parser.addoption(
        "--run-embedding",
        action="store_true",
        default=False,
        help="使用已准备的真实本地模型；缺失或失败时不自动跳过",
    )
    parser.addoption(
        "--run-qdrant",
        action="store_true",
        default=False,
        help="连接真实 Qdrant；服务不可用时失败，不自动跳过",
    )
    parser.addoption(
        "--run-qdrant-restart",
        action="store_true",
        default=False,
        help="显式允许重启已核对身份的本项目 Qdrant 容器",
    )
    parser.addoption("--docker-exe", default=None, help="用户授权的 Docker 可执行文件绝对路径")
    parser.addoption("--qdrant-container-id", default=None, help="允许重启的容器完整 ID")
    parser.addoption("--docker-context", default="desktop-linux", help="用户授权的 Docker 上下文")


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "history_audit: 依赖未随源码发布的历史原件；只读且不执行真实模型"
    )
    config.addinivalue_line("markers", "llm: 需要显式启用真实本地Ollama")
    config.addinivalue_line("markers", "embedding: 需要显式启用的真实本地模型测试")
    config.addinivalue_line("markers", "qdrant_restart: 需要单独授权重启项目容器的持久化验证")
    if config.getoption("--run-qdrant-restart"):
        if not config.getoption("--run-qdrant"):
            raise pytest.UsageError("--run-qdrant-restart 必须同时指定 --run-qdrant")
        for option in ("--docker-exe", "--qdrant-container-id", "--docker-context"):
            if not config.getoption(option):
                raise pytest.UsageError(f"重启验证缺少必要参数：{option}")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    skip_service = pytest.mark.skip(reason="真实 Qdrant 测试需要显式传入 --run-qdrant")
    skip_restart = pytest.mark.skip(reason="容器重启需要单独传入 --run-qdrant-restart 及身份参数")
    for item in items:
        if "history_audit" in item.keywords and not config.getoption("--run-history-audits"):
            item.add_marker(pytest.mark.skip(reason="本地历史审计需要 --run-history-audits"))
        if "llm" in item.keywords and not config.getoption("--run-llm"):
            item.add_marker(pytest.mark.skip(reason="真实LLM需要 --run-llm"))
        if "embedding" in item.keywords and not config.getoption("--run-embedding"):
            item.add_marker(pytest.mark.skip(reason="真实模型测试需要 --run-embedding"))
        if "qdrant_restart" in item.keywords and not config.getoption("--run-qdrant-restart"):
            item.add_marker(skip_restart)
        elif "qdrant" in item.keywords and not config.getoption("--run-qdrant"):
            item.add_marker(skip_service)


@pytest.fixture(autouse=True)
def isolated_settings_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    # 外部开发配置不能改变默认配置和错误分支测试的结果。
    monkeypatch.delenv("ENGRAG_QDRANT_URL", raising=False)
    monkeypatch.delenv("ENGRAG_QDRANT_TIMEOUT_SECONDS", raising=False)
    for name in (
        "ACCESS_TOKEN",
        "DATA_DIR",
        "CHUNK_SIZE",
        "CHUNK_OVERLAP",
        "UPLOAD_TIMEOUT_SECONDS",
        "EMBEDDING_ENABLED",
        "BLOCKED_DOCUMENT_IDS",
        "LLM_MODE",
        "OLLAMA_URL",
        "OLLAMA_MODEL",
        "OLLAMA_MODEL_DIGEST",
        "LLM_TIMEOUT_SECONDS",
        "LLM_CONTEXT_TOKENS",
        "LLM_MAX_OUTPUT_TOKENS",
        "LLM_MAX_CALLS",
        "RAG_TIMEOUT_SECONDS",
    ):
        monkeypatch.delenv(f"ENGRAG_{name}", raising=False)


@pytest.fixture
def application(tmp_path):
    import secrets

    from fastapi.testclient import TestClient
    from pydantic import SecretStr

    from engrag.core.config import Settings
    from engrag.main import create_app

    token = secrets.token_urlsafe(32)
    configuration = Settings(access_token=SecretStr(token), data_dir=tmp_path / "store")
    app = create_app(configuration)
    with TestClient(app) as client:
        yield client, {"Authorization": f"Bearer {token}"}, app, configuration


@pytest.fixture
def synthetic_experiment_inputs(tmp_path, monkeypatch):
    """为实验守卫生成公开合成输入；私有历史路径只映射到本次临时目录。"""
    import copy
    import hashlib
    import json
    from uuid import NAMESPACE_URL, uuid5

    import r2b_pilot as pilot
    import r2e_experiment as previous
    import r2f_evidence_layout as layout

    from engrag.core.config import PROJECT_ROOT
    from engrag.modules.rag import service
    from engrag.modules.rag.schemas import answer_schema
    from engrag.modules.retrieval.schemas import Evidence, SourcePosition

    original_read, original_sha = pilot.read, pilot.sha
    pair = original_read(pilot.PAIR_PATH)
    query = "What should the service preserve?"

    def identity(name):
        return uuid5(NAMESPACE_URL, f"engrag-studio/unit-experiment/{name}")

    def evidence(rank, text):
        kb, revision = identity("kb"), identity(f"revision-{rank}")
        digest = hashlib.sha256(text.encode()).hexdigest()
        return Evidence(
            knowledge_base_id=kb,
            generation_id=identity("generation"),
            document_id=identity(f"document-{rank}"),
            revision_id=revision,
            chunk_set_id=identity(f"chunk-set-{rank}"),
            chunk_id=identity(f"chunk-{rank}"),
            title=f"synthetic-{rank}.txt",
            source_url=f"/api/v1/knowledge-bases/{kb}/revisions/{revision}/source",
            text=text,
            position=SourcePosition(
                start_char=0,
                end_char=len(text),
                start_byte=0,
                end_byte=len(text.encode()),
                start_line=1,
                end_line=max(1, len(text.splitlines())),
            ),
            chunk_sha256=digest,
            source_sha256=digest,
            rank=rank,
            raw_score=1 / rank,
        ).model_dump(mode="json")

    # 首块足够短，其余候选超过模型准入上限；测试保留完整候选选择行为。
    selected = evidence(1, "# Synthetic\nKeep evidence, preserve ordering; report gaps!\n")
    candidates = [selected, *(evidence(rank, "Unselected context. " * 220) for rank in range(2, 6))]
    messages = service.messages_for(query, (Evidence.model_validate(selected),))
    arm = {
        "selected_evidence": [selected],
        "selected_ids": [selected["chunk_id"]],
        "user_message": messages[1],
        "would_call_model": True,
    }
    inputs = {
        "pair": pair,
        "cases": {
            "A08": {
                "case": {"query": query, "kb": "synthetic"},
                "frozen": {
                    "knowledge_base_id": selected["knowledge_base_id"],
                    "generation_id": selected["generation_id"],
                    "query": query,
                    "arms": {name: copy.deepcopy(arm) for name in pair["arms"]},
                },
            }
        },
        "schema": answer_schema(),
        "input_hashes": {},
        "fixture": {},
        "corpus": {},
    }
    records = {
        PROJECT_ROOT / ".cache/test-results/r2-b-pilot/02-A08-v3/result.json": {
            "selected_evidence": [selected],
            "provider": [{"request": {"messages": messages}}],
            "rag_retrieval": {"evidence": candidates},
        },
        previous.ROOT / "evaluation-plan.json": {"kind": "synthetic_unit_fixture"},
        layout.ROOT / "evaluation-plan.json": {"kind": "synthetic_unit_fixture"},
    }
    mapped = {}
    for number, (historical_path, content) in enumerate(records.items()):
        target = tmp_path / f"synthetic-record-{number}.json"
        target.write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
        mapped[historical_path] = target
    monkeypatch.setattr(previous, "_ORIGINAL_LOAD", lambda: copy.deepcopy(inputs))
    monkeypatch.setattr(pilot, "read", lambda path: original_read(mapped.get(path, path)))
    monkeypatch.setattr(pilot, "sha", lambda path: original_sha(mapped.get(path, path)))
    return {"selected_evidence": [selected], "full_candidates": candidates, "query": query}
