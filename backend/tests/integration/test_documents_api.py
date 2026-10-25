"""认证、文档版本与来源映射使用真实 SQLite 和真实临时原文目录。"""

import hashlib
import secrets
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from engrag.core.config import Settings
from engrag.main import create_app


def create_kb(client, headers, name="示例知识库") -> str:
    response = client.post("/api/v1/knowledge-bases", headers=headers, json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def upload(client, headers, kb_id, value: bytes, filename="说明.md"):
    return client.post(
        f"/api/v1/knowledge-bases/{kb_id}/documents",
        params={"filename": filename},
        headers={**headers, "Content-Type": "application/octet-stream"},
        content=value,
    )


def test_missing_wrong_and_valid_tokens_and_public_health(application, caplog) -> None:
    client, headers, app, configuration = application
    for authentication in (
        {},
        {"Authorization": "Bearer " + secrets.token_urlsafe(32)},
        {"Authorization": "Basic ignored"},
    ):
        response = client.get("/api/v1/knowledge-bases", headers=authentication)
        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"
        assert response.json()["error"]["request_id"] == response.headers["x-request-id"]
    assert client.get("/api/v1/knowledge-bases", headers=headers).status_code == 200
    assert client.get("/health/live").json() == {"status": "alive"}
    secret = configuration.access_token.get_secret_value()
    assert secret not in client.get("/openapi.json").text
    assert secret not in caplog.text


def test_no_configured_token_fails_closed_without_creating_storage(tmp_path: Path) -> None:
    with TestClient(create_app(Settings(data_dir=tmp_path / "unused"))) as client:
        result = client.get("/api/v1/knowledge-bases")
        assert result.status_code == 503
        assert result.json()["error"]["code"] == "AUTH_NOT_CONFIGURED"
        assert client.get("/health/live").status_code == 200
    assert not (tmp_path / "unused").exists()


def test_authentication_happens_before_body_is_consumed(application) -> None:
    client, headers, app, configuration = application

    def forbidden_body():
        pytest.fail("未授权请求不应读取正文")
        yield b"ignored"

    result = client.post("/api/v1/knowledge-bases", content=forbidden_body())
    assert result.status_code == 401


def test_upload_idempotency_history_and_return_to_old_content(application) -> None:
    client, headers, app, configuration = application
    kb = create_kb(client, headers)
    first_data = "# 说明\r\n业务文档\n```java\nclass A {}\n```\n".encode()
    first = upload(client, headers, kb, first_data)
    assert first.status_code == 201, first.text
    first = first.json()
    repeated = upload(client, headers, kb, first_data).json()
    assert repeated["revision"]["id"] == first["revision"]["id"]
    assert repeated["chunk_set"]["id"] == first["chunk_set"]["id"]
    assert repeated["revision_reused"] and not repeated["head_changed"]
    second = upload(client, headers, kb, b"changed content").json()
    assert second["revision"]["id"] != first["revision"]["id"]
    restored = upload(client, headers, kb, first_data).json()
    assert restored["revision"]["id"] == first["revision"]["id"]
    assert restored["revision_reused"] and restored["head_changed"]
    revisions = client.get(
        f"/api/v1/knowledge-bases/{kb}/documents/{first['document_id']}/revisions", headers=headers
    )
    assert len(revisions.json()) == 2
    assert (
        client.get(f"/api/v1/knowledge-bases/{kb}", headers=headers).json()["corpus_revision"] == 3
    )
    source = client.get(
        f"/api/v1/knowledge-bases/{kb}/revisions/{first['revision']['id']}/source", headers=headers
    )
    assert source.content == first_data
    assert source.headers["x-content-type-options"] == "nosniff"
    assert first["revision"]["content_sha256"] == hashlib.sha256(first_data).hexdigest()
    attempt = client.get(
        f"/api/v1/knowledge-bases/{kb}/imports/{first['attempt_id']}", headers=headers
    )
    assert attempt.json()["state"] == "ready"


def test_chunks_return_exact_unicode_byte_and_line_ranges(application) -> None:
    client, headers, app, configuration = application
    kb = create_kb(client, headers)
    text = "\ufeff# 中文标题\r\n" + "English 与中文🙂\r单行\n```python\nprint('x')\n```\n" * 30
    data = text.encode()
    result = upload(client, headers, kb, data).json()
    revision, chunk_set = result["revision"]["id"], result["chunk_set"]["id"]
    response = client.get(
        f"/api/v1/knowledge-bases/{kb}/revisions/{revision}/chunk-sets/{chunk_set}/chunks",
        headers=headers,
    )
    assert response.status_code == 200, response.text
    values = response.json()
    assert values["total"] == len(values["items"]) > 1
    for chunk in values["items"]:
        assert chunk["text"] == text[chunk["start_char"] : chunk["end_char"]]
        assert chunk["text"].encode() == data[chunk["start_byte"] : chunk["end_byte"]]
        assert chunk["revision_id"] == revision
        assert chunk["start_line"] <= chunk["end_line"]


@pytest.mark.parametrize(
    ("name", "data", "status"),
    [
        ("../x.txt", b"text", 400),
        ("C:\\x.txt", b"text", 400),
        ("CON.txt", b"text", 400),
        ("wrong.pdf", b"text", 415),
        ("wrong.txt", b"\xff", 422),
        ("empty.txt", b" \r\n", 422),
        ("binary.txt", b"a\x00b", 422),
        ("large.txt", b"a" * (1048576 + 1), 413),
    ],
)
def test_invalid_upload_creates_no_document(application, name, data, status) -> None:
    client, headers, app, configuration = application
    kb = create_kb(client, headers)
    result = upload(client, headers, kb, data, name)
    assert result.status_code == status, result.text
    assert client.get(f"/api/v1/knowledge-bases/{kb}/documents", headers=headers).json() == []
    assert list((configuration.data_dir / "blobs").iterdir()) == []


def test_actual_stream_size_not_content_length_is_enforced(application) -> None:
    client, headers, app, configuration = application
    kb = create_kb(client, headers)

    def body():
        yield b"a" * 524288
        yield b"b" * 524289

    result = client.post(
        f"/api/v1/knowledge-bases/{kb}/documents",
        params={"filename": "large.txt"},
        headers={**headers, "Content-Type": "text/plain"},
        content=body(),
    )
    assert result.status_code == 413


def test_scopes_names_media_and_swagger_contract(application) -> None:
    client, headers, app, configuration = application
    a = create_kb(client, headers, "甲")
    b = create_kb(client, headers, "乙")
    result = upload(client, headers, a, b"original", "SAME.TXT").json()
    other = upload(client, headers, a, b"original", "same.txt").json()
    assert result["document_id"] == other["document_id"]
    revision = result["revision"]["id"]
    assert (
        client.get(
            f"/api/v1/knowledge-bases/{b}/revisions/{revision}/source", headers=headers
        ).status_code
        == 404
    )
    assert upload(client, headers, str(uuid4()), b"sample").status_code == 404
    path = f"/api/v1/knowledge-bases/{a}/documents"
    for extra in (
        {"Content-Type": "application/pdf"},
        {"Content-Type": "text/plain; charset=gbk"},
        {"Content-Encoding": "gzip"},
    ):
        response = client.post(
            path, params={"filename": "x.txt"}, headers={**headers, **extra}, content=b"text"
        )
        assert response.status_code == 415
    schema = client.get("/openapi.json").json()
    operation = schema["paths"]["/api/v1/knowledge-bases/{kb_id}/documents"]["post"]
    assert operation["security"] == [{"HTTPBearer": []}]
    assert (
        operation["requestBody"]["content"]["application/octet-stream"]["schema"]["format"]
        == "binary"
    )


def test_new_chunk_parameters_create_derived_set_not_new_revision(application) -> None:
    from engrag.modules.knowledge.chunking import ChunkParameters

    client, headers, app, configuration = application
    kb = create_kb(client, headers)
    data = b"repeatable source text " * 30
    first = upload(client, headers, kb, data).json()
    app.state.knowledge_service.parameters = ChunkParameters(20, 4)
    second = upload(client, headers, kb, data).json()
    assert first["revision"]["id"] == second["revision"]["id"]
    assert first["chunk_set"]["id"] != second["chunk_set"]["id"]
    assert len(second["revision"]["chunk_sets"]) == 2
    assert second["revision"]["chunk_sets_total"] == 2
    assert (
        client.get(f"/api/v1/knowledge-bases/{kb}", headers=headers).json()["corpus_revision"] == 1
    )


def test_duplicate_authorization_and_oversize_json_are_rejected(application) -> None:
    client, headers, app, configuration = application
    result = client.get(
        "/api/v1/knowledge-bases",
        headers=[
            ("Authorization", headers["Authorization"]),
            ("Authorization", headers["Authorization"]),
        ],
    )
    assert result.status_code == 401

    def large_json():
        yield b'{"name":"'
        yield b"x" * 1048576
        yield b'"}'

    result = client.post(
        "/api/v1/knowledge-bases",
        headers={**headers, "Content-Type": "application/json"},
        content=large_json(),
    )
    assert result.status_code == 413
    assert result.json()["error"]["code"] == "FILE_TOO_LARGE"


def test_lists_can_continue_past_first_page_with_stable_order(application) -> None:
    client, headers, app, configuration = application
    kb = create_kb(client, headers, "分页甲")
    create_kb(client, headers, "分页乙")
    first = client.get("/api/v1/knowledge-bases?limit=1", headers=headers).json()
    next_page = client.get("/api/v1/knowledge-bases?limit=1&offset=1", headers=headers).json()
    assert len(first) == len(next_page) == 1 and first[0]["id"] != next_page[0]["id"]
    a = upload(client, headers, kb, b"a", "a.txt").json()
    b = upload(client, headers, kb, b"b", "b.txt").json()
    documents = []
    for offset in (0, 1):
        documents.extend(
            client.get(
                f"/api/v1/knowledge-bases/{kb}/documents?limit=1&offset={offset}", headers=headers
            ).json()
        )
    assert {item["id"] for item in documents} == {a["document_id"], b["document_id"]}
    c = upload(client, headers, kb, b"changed", "a.txt").json()
    history = []
    path = f"/api/v1/knowledge-bases/{kb}/documents/{a['document_id']}/revisions"
    for offset in (0, 1):
        history.extend(
            client.get(path, params={"limit": 1, "offset": offset}, headers=headers).json()
        )
    assert [item["id"] for item in history] == [a["revision"]["id"], c["revision"]["id"]]
    assert client.get(path, params={"limit": 201}, headers=headers).status_code == 422
    assert client.get(path, params={"offset": -1}, headers=headers).status_code == 422
