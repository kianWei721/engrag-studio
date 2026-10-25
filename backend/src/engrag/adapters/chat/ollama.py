"""本地Ollama非流式结构化适配；固定身份、有限响应、无自动下载或回退。"""

import asyncio
import hashlib
import json
import time

import httpx

from engrag.adapters.chat.base import ChatCompletion, ChatModelError, admission_bytes
from engrag.core.config import Settings


def strict_json(raw: bytes | str):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("JSON包含重复键")
            result[key] = value
        return result

    def reject(value):
        raise ValueError("JSON包含非有限常量")

    return json.loads(raw, object_pairs_hook=unique, parse_constant=reject)


class OllamaChatModel:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None):
        self.settings = settings
        self._permit = asyncio.Semaphore(1)
        self.client = client or httpx.AsyncClient(
            base_url=str(settings.ollama_url),
            timeout=settings.llm_timeout_seconds,
            trust_env=False,
            follow_redirects=False,
        )

    async def close(self) -> None:
        await self.client.aclose()

    async def _json(self, method: str, path: str, body: dict | None = None) -> dict:
        async with self.client.stream(method, path, json=body) as response:
            if response.status_code != 200:
                raise ChatModelError("OLLAMA_HTTP_ERROR")
            data = bytearray()
            async for part in response.aiter_bytes():
                data.extend(part)
                if len(data) > 1024 * 1024:
                    raise ChatModelError("OLLAMA_RESPONSE_TOO_LARGE")
        try:
            value = strict_json(data)
            if not isinstance(value, dict):
                raise ValueError()
            return value
        except (ValueError, RecursionError, UnicodeError):
            raise ChatModelError("OLLAMA_RESPONSE_INVALID") from None

    async def identity(self) -> dict:
        expected = self.settings.ollama_model_digest
        if not expected:
            raise ChatModelError("MODEL_DIGEST_NOT_PINNED")
        version = await self._json("GET", "/api/version")
        if version.get("version") != "0.40.10":
            raise ChatModelError("OLLAMA_VERSION_UNVERIFIED")
        tags = await self._json("GET", "/api/tags")
        found = next(
            (m for m in tags.get("models", []) if m.get("name") == self.settings.ollama_model), None
        )
        if not found or str(found.get("digest", "")).removeprefix("sha256:") != expected:
            raise ChatModelError("MODEL_IDENTITY_MISMATCH")
        shown = await self._json("POST", "/api/show", {"model": self.settings.ollama_model})
        details = shown.get("details", {})
        metadata = shown.get("model_info", {})
        architecture = metadata.get("general.architecture")
        maximum = metadata.get(f"{architecture}.context_length")
        if not isinstance(maximum, int) or maximum < self.settings.llm_context_tokens:
            raise ChatModelError("MODEL_CONTEXT_UNSUPPORTED")
        return {
            "provider": "ollama",
            "is_mock": False,
            "name": self.settings.ollama_model,
            "digest": expected,
            "server_version": version.get("version"),
            "parameter_size": details.get("parameter_size"),
            "quantization": details.get("quantization_level"),
            "architecture": architecture,
            "model_context_limit": maximum,
            "tokenizer": {
                "model": metadata.get("tokenizer.ggml.model"),
                "pre": metadata.get("tokenizer.ggml.pre"),
                "identity": "covered_by_model_digest",
            },
            "template_sha256": hashlib.sha256(shown.get("template", "").encode()).hexdigest(),
            "system_sha256": hashlib.sha256(shown.get("system", "").encode()).hexdigest(),
            "system_utf8_bytes": len(shown.get("system", "").encode()),
            "parameters_sha256": hashlib.sha256(shown.get("parameters", "").encode()).hexdigest(),
            "context_tokens": self.settings.llm_context_tokens,
            "max_output_tokens": self.settings.llm_max_output_tokens,
            "think": False,
            "temperature": 0,
            "seed": 0,
            "num_thread": 2,
            "keep_alive_seconds": 60,
            "truncate": False,
            "context_shift": False,
        }

    def admission_bytes(self, messages: list[dict[str, str]], schema: dict) -> int:
        # 保守准入而非通用精确tokenizer；模板与服务端实际计数仍需单独验证。
        return admission_bytes(messages, schema)

    async def chat(self, messages: list[dict[str, str]], schema: dict) -> ChatCompletion:
        started = time.perf_counter()
        if len(messages) != 2 or [m.get("role") for m in messages] != ["system", "user"]:
            raise ChatModelError("CHAT_INPUT_INVALID")
        if (
            self.admission_bytes(messages, schema) + self.settings.llm_max_output_tokens
            > self.settings.llm_context_tokens
        ):
            raise ChatModelError("CONTEXT_BUDGET_EXCEEDED")
        try:
            async with asyncio.timeout(self.settings.llm_timeout_seconds):
                async with self._permit:
                    before = await self.identity()
                    if (
                        self.admission_bytes(messages, schema)
                        + before["system_utf8_bytes"]
                        + self.settings.llm_max_output_tokens
                        > self.settings.llm_context_tokens
                    ):
                        raise ChatModelError("CONTEXT_BUDGET_EXCEEDED")
                    raw = await self._json(
                        "POST",
                        "/api/chat",
                        {
                            "model": self.settings.ollama_model,
                            "messages": messages,
                            "stream": False,
                            "truncate": False,
                            "shift": False,
                            "format": schema,
                            "think": False,
                            "keep_alive": "60s",
                            "options": {
                                "temperature": 0,
                                "seed": 0,
                                "num_ctx": self.settings.llm_context_tokens,
                                "num_predict": self.settings.llm_max_output_tokens,
                                "num_thread": 2,
                            },
                        },
                    )
                    if (
                        raw.get("model") != self.settings.ollama_model
                        or raw.get("done") is not True
                    ):
                        raise ChatModelError("OLLAMA_RESPONSE_INVALID")
                    if raw.get("done_reason") != "stop":
                        raise ChatModelError("MODEL_OUTPUT_INCOMPLETE")
                    message = raw.get("message", {})
                    if message.get("role") != "assistant" or message.get("tool_calls"):
                        raise ChatModelError("OLLAMA_RESPONSE_INVALID")
                    payload = strict_json(message.get("content", ""))
                    if not isinstance(payload, dict):
                        raise ChatModelError("MODEL_OUTPUT_INVALID")
                    after = await self.identity()
                    if before != after:
                        raise ChatModelError("MODEL_IDENTITY_CHANGED")
                    usage = {
                        key: raw.get(key)
                        for key in (
                            "prompt_eval_count",
                            "eval_count",
                            "total_duration",
                            "load_duration",
                            "prompt_eval_duration",
                            "eval_duration",
                        )
                    }
                    if any(
                        value is not None
                        and (isinstance(value, bool) or not isinstance(value, int) or value < 0)
                        for value in usage.values()
                    ):
                        raise ChatModelError("OLLAMA_USAGE_INVALID")
                    if (
                        usage["prompt_eval_count"] is not None
                        and usage["prompt_eval_count"] + self.settings.llm_max_output_tokens
                        > self.settings.llm_context_tokens
                    ):
                        raise ChatModelError("CONTEXT_BUDGET_EXCEEDED")
                    return ChatCompletion(
                        payload, before, usage, (time.perf_counter() - started) * 1000
                    )
        except ChatModelError:
            raise
        except (TimeoutError, httpx.TimeoutException):
            raise ChatModelError("OLLAMA_TIMEOUT") from None
        except httpx.RequestError:
            raise ChatModelError("OLLAMA_UNAVAILABLE") from None
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            raise ChatModelError("MODEL_OUTPUT_INVALID") from None
