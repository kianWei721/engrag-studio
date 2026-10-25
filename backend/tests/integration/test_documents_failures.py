"""真实数据库和文件系统配合故障注入，检查不可变性和半成品边界。"""

import asyncio
import hashlib
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import IntegrityError, OperationalError

from engrag.main import create_app
from engrag.modules.knowledge.models import DocumentRevision, ImportAttempt
from engrag.modules.knowledge.storage import StorageFailure


def create_kb(client, headers):
    result = client.post("/api/v1/knowledge-bases", headers=headers, json={"name": "失败验证"})
    assert result.status_code == 201
    return result.json()["id"]


def upload(client, headers, kb, data=b"source", filename="sample.txt"):
    return client.post(
        f"/api/v1/knowledge-bases/{kb}/documents",
        headers=headers,
        params={"filename": filename},
        content=data,
    )


def attempt_view(client, headers, kb, response):
    identifier = response.json()["error"]["attempt_id"]
    result = client.get(f"/api/v1/knowledge-bases/{kb}/imports/{identifier}", headers=headers)
    assert result.status_code == 200
    return result.json()


def test_partial_file_write_failure_is_recorded_and_cleaned(application, monkeypatch) -> None:
    client, headers, app, settings = application
    kb = create_kb(client, headers)
    original = os.write
    calls = 0

    def broken_write(descriptor, value):
        nonlocal calls
        calls += 1
        if calls > 1:
            raise OSError("private internal file failure")
        return original(descriptor, value[:3])

    with monkeypatch.context() as patch:
        patch.setattr(os, "write", broken_write)
        response = upload(client, headers, kb, b"more than three bytes")
    assert response.status_code == 503
    assert "private internal" not in response.text
    record = attempt_view(client, headers, kb, response)
    assert record["state"] == "failed"
    assert record["artifact_state"] == "none"
    assert list((settings.data_dir / "blobs").iterdir()) == []
    assert client.get(f"/api/v1/knowledge-bases/{kb}/documents", headers=headers).json() == []


def test_database_failure_mid_transaction_rolls_back_all_business_rows(application) -> None:
    client, headers, app, settings = application
    kb = create_kb(client, headers)
    engine = app.state.knowledge_service.db.engine

    def fail_chunks(connection, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("INSERT INTO CHUNKS"):
            raise OperationalError("injected statement", None, RuntimeError("private DB detail"))

    event.listen(engine, "before_cursor_execute", fail_chunks)
    try:
        response = upload(client, headers, kb)
    finally:
        event.remove(engine, "before_cursor_execute", fail_chunks)
    assert response.status_code == 503
    assert "private DB detail" not in response.text
    record = attempt_view(client, headers, kb, response)
    assert record["state"] == "failed" and record["artifact_state"] == "none"
    assert list((settings.data_dir / "blobs").iterdir()) == []
    with engine.connect() as connection:
        for table in ("documents", "document_revisions", "chunk_sets", "chunks"):
            assert connection.exec_driver_sql(f"SELECT count(*) FROM {table}").scalar() == 0


def test_commit_acknowledgement_failure_never_deletes_committed_source(
    application, monkeypatch
) -> None:
    client, headers, app, settings = application
    kb = create_kb(client, headers)
    value = app.state.knowledge_service
    original = value._commit_upload

    def commit_then_fail(*arguments):
        original(*arguments)
        raise OperationalError("lost acknowledgement", None, RuntimeError("uncertain commit"))

    monkeypatch.setattr(value, "_commit_upload", commit_then_fail)
    response = upload(client, headers, kb, b"committed bytes")
    assert response.status_code == 201, response.text
    revision = response.json()["revision"]["id"]
    assert (
        client.get(
            f"/api/v1/knowledge-bases/{kb}/revisions/{revision}/source", headers=headers
        ).content
        == b"committed bytes"
    )
    assert len(list((settings.data_dir / "blobs").iterdir())) == 1


def test_unverifiable_commit_keeps_intent_and_file_for_restart(application, monkeypatch) -> None:
    client, headers, app, settings = application
    kb = create_kb(client, headers)
    value = app.state.knowledge_service
    sessions = value.db.sessions

    def unavailable_session(*arguments, **keywords):
        raise OperationalError("unavailable", None, RuntimeError("DB down"))

    def cannot_commit(*arguments):
        monkeypatch.setattr(value.db, "sessions", unavailable_session)
        raise OperationalError("unknown outcome", None, RuntimeError("DB down"))

    with monkeypatch.context() as patch:
        patch.setattr(value, "_commit_upload", cannot_commit)
        response = upload(client, headers, kb)
        monkeypatch.setattr(value.db, "sessions", sessions)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "IMPORT_RESULT_UNCONFIRMED"
    record = attempt_view(client, headers, kb, response)
    assert record["state"] == "processing"
    assert len(list((settings.data_dir / "blobs").iterdir())) == 1


def test_compensation_failure_is_explainable_not_ready(application, monkeypatch) -> None:
    client, headers, app, settings = application
    kb = create_kb(client, headers)
    value = app.state.knowledge_service

    def fail_commit(*arguments):
        raise OperationalError("failure", None, RuntimeError("DB failure"))

    def fail_cleanup(*arguments):
        raise StorageFailure("cleanup unavailable")

    monkeypatch.setattr(value, "_commit_upload", fail_commit)
    monkeypatch.setattr(value.storage, "discard_owned", fail_cleanup)
    result = upload(client, headers, kb)
    record = attempt_view(client, headers, kb, result)
    assert record["state"] == "failed" and record["artifact_state"] == "present"
    assert client.get(f"/api/v1/knowledge-bases/{kb}/documents", headers=headers).json() == []


def test_retry_does_not_pretend_corrupted_existing_source_is_ready(application) -> None:
    client, headers, app, settings = application
    kb = create_kb(client, headers)
    original = upload(client, headers, kb).json()
    next((settings.data_dir / "blobs").iterdir()).write_bytes(b"corrupted")
    response = upload(client, headers, kb)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SOURCE_UNAVAILABLE"
    record = attempt_view(client, headers, kb, response)
    assert record["state"] == "failed"
    with app.state.knowledge_service.db.sessions() as session:
        assert session.scalar(select(func.count()).select_from(DocumentRevision)) == 1
    assert (
        client.get(
            f"/api/v1/knowledge-bases/{kb}/revisions/{original['revision']['id']}/source",
            headers=headers,
        ).status_code
        == 503
    )


def test_initial_database_failure_creates_no_artifact(application, monkeypatch) -> None:
    client, headers, app, settings = application
    kb = create_kb(client, headers)

    def fail_intent(connection, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("INSERT INTO IMPORT_ATTEMPTS"):
            raise OperationalError("failure", None, RuntimeError("intent failure"))

    engine = app.state.knowledge_service.db.engine
    event.listen(engine, "before_cursor_execute", fail_intent)
    try:
        response = upload(client, headers, kb)
    finally:
        event.remove(engine, "before_cursor_execute", fail_intent)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "INTENT_UNCONFIRMED"
    assert list((settings.data_dir / "blobs").iterdir()) == []


@pytest.mark.parametrize("table", ["document_revisions", "chunk_sets", "chunks"])
@pytest.mark.parametrize("operation", ["UPDATE", "DELETE"])
def test_immutable_records_are_enforced_by_real_sqlite(application, table, operation) -> None:
    client, headers, app, settings = application
    kb = create_kb(client, headers)
    result = upload(client, headers, kb).json()
    statement = f"DELETE FROM {table}" if operation == "DELETE" else f"UPDATE {table} SET id=id"
    with pytest.raises(IntegrityError), app.state.knowledge_service.db.engine.begin() as connection:
        connection.exec_driver_sql(statement)
    assert (
        client.get(
            f"/api/v1/knowledge-bases/{kb}/revisions/{result['revision']['id']}/source",
            headers=headers,
        ).content
        == b"source"
    )


def test_foreign_keys_reject_other_document_head_and_chunk_revision(application) -> None:
    client, headers, app, settings = application
    kb = create_kb(client, headers)
    a = upload(client, headers, kb, b"first", "first.txt").json()
    b = upload(client, headers, kb, b"second", "second.txt").json()
    engine = app.state.knowledge_service.db.engine
    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(
            text("UPDATE documents SET current_revision_id=:revision WHERE id=:document"),
            {"revision": b["revision"]["id"], "document": a["document_id"]},
        )
    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO chunks(id,chunk_set_id,revision_id,ordinal,start_char,end_char,"
                "start_byte,end_byte,start_line,end_line,content_sha256) "
                "VALUES(:id,:set,:revision,99,0,1,0,1,1,1,:hash)"
            ),
            {
                "id": str(uuid4()),
                "set": a["chunk_set"]["id"],
                "revision": b["revision"]["id"],
                "hash": "0" * 64,
            },
        )


def test_symlink_source_is_rejected_without_reading_target(application) -> None:
    client, headers, app, settings = application
    kb = create_kb(client, headers)
    result = upload(client, headers, kb).json()
    outside = settings.data_dir.parent / "outside.txt"
    outside.write_bytes(b"outside sentinel")
    blob = next((settings.data_dir / "blobs").iterdir())
    blob.unlink()
    blob.symlink_to(outside)
    response = client.get(
        f"/api/v1/knowledge-bases/{kb}/revisions/{result['revision']['id']}/source", headers=headers
    )
    assert response.status_code == 503
    assert b"outside sentinel" not in response.content
    assert outside.read_bytes() == b"outside sentinel"


def test_interrupted_intent_survives_and_is_marked_on_new_lifespan(tmp_path: Path) -> None:
    import secrets

    from pydantic import SecretStr

    from engrag.core.config import Settings

    configuration = Settings(
        access_token=SecretStr(secrets.token_urlsafe(32)), data_dir=tmp_path / "store"
    )
    headers = {"Authorization": "Bearer " + configuration.access_token.get_secret_value()}
    identifier = str(uuid4())
    key = f"{uuid4().hex}.blob"
    with TestClient(create_app(configuration)) as first:
        kb = create_kb(first, headers)
        value = first.app.state.knowledge_service
        timestamp = datetime.now(UTC).isoformat()
        with value.db.sessions.begin() as session:
            session.add(
                ImportAttempt(
                    id=identifier,
                    knowledge_base_id=kb,
                    source_name="interrupted.txt",
                    content_sha256=hashlib.sha256(b"incomplete").hexdigest(),
                    planned_blob_key=key,
                    state="processing",
                    artifact_state="none",
                    created_at=timestamp,
                    updated_at=timestamp,
                )
            )
        value.storage.write_blob(key, b"incomplete")
    with TestClient(create_app(configuration)) as second:
        record = second.get(
            f"/api/v1/knowledge-bases/{kb}/imports/{identifier}", headers=headers
        ).json()
        assert record["state"] == "interrupted" and record["artifact_state"] == "present"
        assert second.get(f"/api/v1/knowledge-bases/{kb}/documents", headers=headers).json() == []


def test_concurrent_duplicate_requests_create_one_revision(application) -> None:
    client, headers, app, settings = application
    kb = create_kb(client, headers)
    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(lambda _: upload(client, headers, kb), range(2)))
    assert sorted(response.status_code for response in responses) == [200, 201]
    assert responses[0].json()["revision"]["id"] == responses[1].json()["revision"]["id"]
    with app.state.knowledge_service.db.sessions() as session:
        assert session.scalar(select(func.count()).select_from(DocumentRevision)) == 1


def test_exact_file_limit_is_accepted(application) -> None:
    client, headers, app, settings = application
    kb = create_kb(client, headers)
    assert upload(client, headers, kb, b"a" * 1048576).status_code == 201


def test_total_stream_deadline_is_enforced(application) -> None:
    client, headers, app, settings = application
    kb = create_kb(client, headers)
    settings.upload_timeout_seconds = 0.01

    async def run():
        async def slow():
            await asyncio.sleep(0.05)
            yield b"source"

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as transport:
            return await transport.post(
                f"/api/v1/knowledge-bases/{kb}/documents",
                params={"filename": "slow.txt"},
                headers=headers,
                content=slow(),
            )

    assert asyncio.run(run()).status_code == 408
