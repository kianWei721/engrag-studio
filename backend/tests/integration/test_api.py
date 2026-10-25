"""通过真实 ASGI 生命周期和 HTTP 替身验证应用契约。"""

from collections.abc import Callable

import httpx
import pytest
from fastapi.testclient import TestClient

from engrag.core.config import Settings
from engrag.main import create_app


@pytest.fixture
def install_qdrant_transport(monkeypatch: pytest.MonkeyPatch):
    original_client = httpx.AsyncClient

    def install(handler: Callable[[httpx.Request], httpx.Response]) -> list[httpx.AsyncClient]:
        clients: list[httpx.AsyncClient] = []

        def factory(**options) -> httpx.AsyncClient:
            options["transport"] = httpx.MockTransport(handler)
            client = original_client(**options)
            clients.append(client)
            return client

        monkeypatch.setattr(httpx, "AsyncClient", factory)
        return clients

    return install


def test_liveness_does_not_probe_unavailable_dependency(install_qdrant_transport) -> None:
    def forbidden_probe(request: httpx.Request) -> httpx.Response:
        pytest.fail("存活检查不应该访问 Qdrant")

    clients = install_qdrant_transport(forbidden_probe)
    with TestClient(create_app(Settings())) as client:
        response = client.get("/health/live")
        assert response.status_code == 200
        assert response.json() == {"status": "alive"}
        assert clients[0].is_closed is False

    assert clients[0].is_closed is True


@pytest.mark.parametrize("dependency_status", [200, 302, 503])
def test_readiness_matches_dependency_status_and_does_not_cache(
    install_qdrant_transport, dependency_status: int
) -> None:
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            dependency_status,
            headers={"Location": "http://untrusted.test/"},
            text="不应返回给客户端的依赖响应",
        )

    install_qdrant_transport(handle)
    with TestClient(create_app(Settings())) as client:
        response = client.get("/health/ready")

    expected_ready = dependency_status == 200
    assert response.status_code == (200 if expected_ready else 503)
    assert response.json() == {
        "status": "ready" if expected_ready else "unready",
        "components": {"qdrant": "up" if expected_ready else "down"},
    }
    assert response.headers["Cache-Control"] == "no-store"
    assert "依赖响应" not in response.text
    assert len(requests) == 1
    assert requests[0].url.path == "/readyz"


def test_readiness_hides_transport_error_details(install_qdrant_transport) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("private-host-and-secret", request=request)

    install_qdrant_transport(handle)
    with TestClient(create_app(Settings())) as client:
        response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["components"]["qdrant"] == "down"
    assert "private-host-and-secret" not in response.text


def test_swagger_and_openapi_describe_readiness_failure() -> None:
    with TestClient(create_app(Settings())) as client:
        assert client.get("/docs").status_code == 200
        response = client.get("/openapi.json")

    assert response.status_code == 200
    responses = response.json()["paths"]["/health/ready"]["get"]["responses"]
    assert "200" in responses
    assert "503" in responses
    assert responses["503"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "/ReadinessResponse"
    )
