"""用户明确批准后执行模型下载；普通API运行从不调用该入口。"""

import asyncio
import json

import httpx

from engrag.adapters.chat.ollama import OllamaChatModel
from engrag.core.config import PROJECT_ROOT, Settings


async def prepare() -> None:
    settings = Settings()
    output = PROJECT_ROOT / ".cache/test-results/ollama-model.json"
    report = {"status": "preparing", "model": settings.ollama_model}
    try:
        async with (
            asyncio.timeout(1800),
            httpx.AsyncClient(
                base_url=str(settings.ollama_url),
                timeout=httpx.Timeout(120, connect=5),
                trust_env=False,
                follow_redirects=False,
            ) as client,
        ):
            version = await client.get("/api/version")
            version.raise_for_status()
            if version.json().get("version") != "0.40.10":
                raise RuntimeError("Ollama版本未验证")
            status, last_bytes, last_status = None, 0, None
            async with client.stream(
                "POST", "/api/pull", json={"model": settings.ollama_model, "stream": True}
            ) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line:
                        continue
                    event = json.loads(line)
                    if event.get("error"):
                        raise RuntimeError("Ollama模型下载失败")
                    status = event.get("status")
                    completed = event.get("completed", 0)
                    if status != last_status or completed - last_bytes > 128 * 1024 * 1024:
                        print(
                            json.dumps(
                                {
                                    "status": status,
                                    "completed": completed,
                                    "total": event.get("total"),
                                }
                            ),
                            flush=True,
                        )
                        last_status, last_bytes = status, completed
            if status != "success":
                raise RuntimeError("模型准备未确认成功")
            tags = (await client.get("/api/tags")).json()
            found = next(m for m in tags["models"] if m["name"] == settings.ollama_model)
            pinned = settings.model_copy(
                update={"ollama_model_digest": found["digest"].removeprefix("sha256:")}
            )
            model = OllamaChatModel(pinned)
            try:
                identity = await model.identity()
            finally:
                await model.close()
            report.update(
                status="ready", model_info=identity, downloaded_size_bytes=found.get("size")
            )
            print(json.dumps(report, ensure_ascii=False), flush=True)
    except BaseException as error:
        report.update(status="failed", error_type=type(error).__name__)
        raise
    finally:
        output.parent.mkdir(parents=True, exist_ok=True)
        if output.is_symlink() or not output.resolve().is_relative_to(PROJECT_ROOT):
            raise RuntimeError("报告路径不属于项目")
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(prepare())
