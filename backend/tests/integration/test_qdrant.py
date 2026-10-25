"""明确启用后只读验证真实 Qdrant，不以 HTTP 替身充当服务验收。"""

import os

import pytest
from fastapi.testclient import TestClient

from engrag.core.config import Settings
from engrag.main import create_app


@pytest.mark.qdrant
def test_application_is_ready_with_real_qdrant() -> None:
    settings = Settings(
        qdrant_url=os.environ.get("ENGRAG_TEST_QDRANT_URL", "http://127.0.0.1:6333"),
    )
    with TestClient(create_app(settings)) as client:
        response = client.get("/health/ready")

    assert response.status_code == 200, "真实 Qdrant 未就绪；本项不能视为通过"
    assert response.json() == {"status": "ready", "components": {"qdrant": "up"}}
