"""验证配置边界，防止无界探测和意外携带凭据。"""

from pathlib import Path

import pytest
from pydantic import ValidationError

from engrag.core.config import Settings


def test_default_settings_use_local_qdrant_and_bounded_timeout() -> None:
    settings = Settings()

    assert str(settings.qdrant_url) == "http://127.0.0.1:6333/"
    assert settings.qdrant_timeout_seconds == 2.0


def test_prefixed_environment_overrides_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENGRAG_QDRANT_URL", "http://localhost:16333")
    monkeypatch.setenv("ENGRAG_QDRANT_TIMEOUT_SECONDS", "0.25")

    settings = Settings()

    assert str(settings.qdrant_url) == "http://localhost:16333/"
    assert settings.qdrant_timeout_seconds == 0.25


def test_settings_do_not_implicitly_load_dotenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text("ENGRAG_QDRANT_TIMEOUT_SECONDS=999\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    assert Settings().qdrant_timeout_seconds == 2.0


@pytest.mark.parametrize(
    "url",
    [
        "not-a-url",
        "ftp://127.0.0.1:6333",
        "http://user:secret@127.0.0.1:6333",
        "http://127.0.0.1:6333/?token=secret",
        "http://127.0.0.1:6333/#private",
        "http://127.0.0.1:6333/other-service",
    ],
)
def test_invalid_service_urls_are_rejected(url: str) -> None:
    with pytest.raises(ValidationError):
        Settings(qdrant_url=url)


@pytest.mark.parametrize("timeout", [0, -1, 10.01, float("inf"), float("-inf"), float("nan")])
def test_nonfinite_or_out_of_range_timeouts_are_rejected(timeout: float) -> None:
    with pytest.raises(ValidationError):
        Settings(qdrant_timeout_seconds=timeout)


def test_timeout_upper_boundary_is_valid() -> None:
    assert Settings(qdrant_timeout_seconds=10).qdrant_timeout_seconds == 10


def test_token_configuration_error_hides_input_and_data_root_cannot_escape() -> None:
    from engrag.core.config import PROJECT_ROOT

    invalid = "sensitive-short-value"
    with pytest.raises(ValidationError) as caught:
        Settings(access_token=invalid)
    assert invalid not in str(caught.value)
    with pytest.raises(ValidationError):
        Settings(data_dir=PROJECT_ROOT.parent / "unapproved")
