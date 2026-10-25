"""使用 HTTP 替身验证探测行为，不连接真实服务。"""

import asyncio

import httpx
import pytest

from engrag.core.health import QdrantProbe


@pytest.mark.parametrize("status_code", [200, 201, 204, 302, 404, 503])
def test_probe_only_accepts_ready_response(status_code: int) -> None:
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(status_code, headers={"Location": "/other"})

    async def run() -> bool:
        async with httpx.AsyncClient(
            base_url="http://qdrant.test:6333",
            transport=httpx.MockTransport(handle),
            follow_redirects=False,
        ) as client:
            return await QdrantProbe(client).ready()

    assert asyncio.run(run()) is (status_code == 200)
    assert len(requests) == 1
    assert requests[0].method == "GET"
    assert requests[0].url.path == "/readyz"


@pytest.mark.parametrize(
    "error_type", [httpx.ConnectError, httpx.ReadTimeout, httpx.RemoteProtocolError]
)
def test_probe_converts_transport_failures_to_unready(
    error_type: type[httpx.RequestError],
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise error_type("包含内部连接信息的错误", request=request)

    async def run() -> bool:
        async with httpx.AsyncClient(
            base_url="http://qdrant.test:6333", transport=httpx.MockTransport(handle)
        ) as client:
            return await QdrantProbe(client).ready()

    assert asyncio.run(run()) is False
