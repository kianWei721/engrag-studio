"""使用Mock HTTP验证适配契约；不作为模型效果或真实服务证明。"""

import asyncio
import json

import httpx
import pytest

from engrag.adapters.chat.base import ChatModelError
from engrag.adapters.chat.fake import FakeChatModel
from engrag.adapters.chat.ollama import OllamaChatModel
from engrag.core.config import Settings

DIGEST = "a" * 64
MESSAGES = [{"role": "system", "content": "Return JSON."}, {"role": "user", "content": "What?"}]
SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}


def responses(request):
    if request.url.path == "/api/version":
        return httpx.Response(200, json={"version": "0.40.10"})
    if request.url.path == "/api/tags":
        return httpx.Response(200, json={"models": [{"name": "qwen3:1.7b", "digest": DIGEST}]})
    if request.url.path == "/api/show":
        return httpx.Response(
            200,
            json={
                "details": {"parameter_size": "test", "quantization_level": "Q4_K_M"},
                "model_info": {"general.architecture": "qwen3", "qwen3.context_length": 40960},
                "template": "test",
                "parameters": "test",
            },
        )
    return httpx.Response(
        200,
        json={
            "model": "qwen3:1.7b",
            "done": True,
            "done_reason": "stop",
            "message": {"role": "assistant", "content": '{"answer":"ok"}'},
            "prompt_eval_count": 20,
            "eval_count": 8,
        },
    )


def run(corrupt=None):
    async def exercise():
        def handler(request):
            result = responses(request)
            return corrupt(request, result) if corrupt else result

        client = httpx.AsyncClient(
            base_url="http://localhost", transport=httpx.MockTransport(handler)
        )
        model = OllamaChatModel(Settings(ollama_model_digest=DIGEST), client)
        try:
            return await model.chat(MESSAGES, SCHEMA)
        finally:
            await model.close()

    return asyncio.run(exercise())


def test_structured_ollama_contract_and_usage():
    seen = []

    def inspect(request, response):
        if request.url.path == "/api/chat":
            body = json.loads(request.content)
            assert body["stream"] is False and body["think"] is False
            assert body["truncate"] is False and body["shift"] is False
            assert body["format"] == SCHEMA and body["options"]["num_ctx"] == 4096
            seen.append(body)
        return response

    result = run(inspect)
    assert seen and result.payload == {"answer": "ok"}
    assert result.usage["prompt_eval_count"] == 20
    assert result.model_info["is_mock"] is False
    assert result.usage["load_duration"] is None


@pytest.mark.parametrize(
    "failure",
    [
        "wrong_digest",
        "bad_json",
        "duplicate_keys",
        "truncated",
        "tools",
        "wrong_model",
        "no_done",
        "large",
    ],
)
def test_bad_output_and_identity_never_return_completion(failure):
    def corrupt(request, response):
        value = response.json()
        if failure == "wrong_digest" and request.url.path == "/api/tags":
            value["models"][0]["digest"] = "b" * 64
        if request.url.path == "/api/chat":
            if failure == "bad_json":
                value["message"]["content"] = "not json"
            if failure == "duplicate_keys":
                value["message"]["content"] = '{"answer":"a","answer":"b"}'
            if failure == "truncated":
                value["done_reason"] = "length"
            if failure == "tools":
                value["message"]["tool_calls"] = [{"function": {"name": "read_file"}}]
            if failure == "wrong_model":
                value["model"] = "other"
            if failure == "no_done":
                value["done"] = False
            if failure == "large":
                return httpx.Response(200, content=b"x" * (1024 * 1024 + 1))
        return httpx.Response(200, json=value)

    with pytest.raises(ChatModelError):
        run(corrupt)


@pytest.mark.parametrize(
    "exception,code",
    [(httpx.ReadTimeout, "OLLAMA_TIMEOUT"), (httpx.ConnectError, "OLLAMA_UNAVAILABLE")],
)
def test_transport_failure_is_explicit(exception, code):
    def corrupt(*args):
        raise exception("private content")

    with pytest.raises(ChatModelError) as failure:
        run(corrupt)
    assert failure.value.code == code


def test_model_change_after_generation_is_rejected():
    count = 0

    def corrupt(request, response):
        nonlocal count
        if request.url.path == "/api/tags":
            count += 1
            if count == 2:
                return httpx.Response(200, json={"models": []})
        return response

    with pytest.raises(ChatModelError):
        run(corrupt)


def test_cancel_waiting_http_call_is_not_mock_success():
    async def exercise():
        entered = asyncio.Event()

        async def handler(request):
            if request.url.path == "/api/chat":
                entered.set()
                await asyncio.Event().wait()
            return responses(request)

        model = OllamaChatModel(
            Settings(ollama_model_digest=DIGEST),
            httpx.AsyncClient(base_url="http://localhost", transport=httpx.MockTransport(handler)),
        )
        try:
            task = asyncio.create_task(model.chat(MESSAGES, SCHEMA))
            await entered.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            await model.close()

    asyncio.run(exercise())


def test_context_budget_is_checked_before_network_and_fake_is_labeled():
    async def exercise():
        model = OllamaChatModel(Settings(ollama_model_digest=DIGEST))
        try:
            with pytest.raises(ChatModelError) as failure:
                await model.chat([MESSAGES[0], {"role": "user", "content": "中" * 2000}], SCHEMA)
            assert failure.value.code == "CONTEXT_BUDGET_EXCEEDED"
        finally:
            await model.close()
        fake = await FakeChatModel().chat(MESSAGES, SCHEMA)
        assert fake.model_info["is_mock"] and fake.usage["eval_count"] is None

    asyncio.run(exercise())


def test_waiting_for_client_permit_consumes_timeout_budget():
    async def exercise():
        model = OllamaChatModel(
            Settings(ollama_model_digest=DIGEST, llm_timeout_seconds=0.03),
            httpx.AsyncClient(
                base_url="http://localhost", transport=httpx.MockTransport(responses)
            ),
        )
        await model._permit.acquire()
        try:
            with pytest.raises(ChatModelError) as failure:
                await model.chat(MESSAGES, SCHEMA)
            assert failure.value.code == "OLLAMA_TIMEOUT"
        finally:
            model._permit.release()
            await model.close()

    asyncio.run(exercise())
