"""先验证真实 SQLite 迁移、受控文件和确定性来源范围。"""

import hashlib
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import inspect, text

from engrag.core.errors import APIError
from engrag.modules.knowledge.chunking import (
    ChunkParameters,
    decode_document,
    split_document,
    validate_filename,
)
from engrag.modules.knowledge.database import Database
from engrag.modules.knowledge.storage import SafeStorage, StorageFailure


def test_real_sqlite_migration_and_reopen(tmp_path: Path) -> None:
    for iteration in range(2):
        storage = SafeStorage(tmp_path / "store")
        database = Database(storage)
        try:
            database.migrate()
            assert set(inspect(database.engine).get_table_names()) == {
                "alembic_version",
                "knowledge_bases",
                "documents",
                "document_revisions",
                "chunk_sets",
                "chunks",
                "import_attempts",
                "index_generations",
                "index_builds",
                "active_indexes",
            }
            with database.engine.begin() as connection:
                assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
                if iteration == 0:
                    connection.execute(
                        text(
                            "INSERT INTO knowledge_bases"
                            "(id,name,name_key,corpus_revision,created_at) "
                            "VALUES('sample','示例','sample',0,'2026-10-24')"
                        )
                    )
                assert (
                    connection.execute(text("SELECT count(*) FROM knowledge_bases")).scalar() == 1
                )
        finally:
            database.close()
            storage.close()


def test_blob_is_exclusive_and_integrity_checked(tmp_path: Path) -> None:
    storage = SafeStorage(tmp_path / "store")
    key = f"{uuid4().hex}.blob"
    data = "中文\r\n```java\nclass A {}\n```\n".encode()
    digest = hashlib.sha256(data).hexdigest()
    try:
        receipt = storage.write_blob(key, data)
        assert storage.read_blob(key, digest, len(data)) == data
        with pytest.raises(StorageFailure):
            storage.write_blob(key, b"replacement")
        assert storage.read_blob(key, digest, len(data)) == data
        with pytest.raises(StorageFailure):
            storage.read_blob(key, "0" * 64, len(data))
        storage.discard_owned(receipt)
        assert storage.blob_state(key) == "none"
    finally:
        storage.close()


def test_managed_root_rejects_symlink_and_second_instance(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / "link").symlink_to(outside, target_is_directory=True)
    with pytest.raises(StorageFailure):
        SafeStorage(tmp_path / "link" / "store")
    assert list(outside.iterdir()) == []
    storage = SafeStorage(tmp_path / "store")
    try:
        with pytest.raises(StorageFailure):
            SafeStorage(tmp_path / "store")
    finally:
        storage.close()


@pytest.mark.parametrize(
    "value", ["../x.txt", "a/b.md", "C:\\x.txt", "con.txt", "x\n.md", "x.txt "]
)
def test_unsafe_names_rejected(value: str) -> None:
    with pytest.raises(APIError):
        validate_filename(value)


@pytest.mark.parametrize("value", [b"\xff", b"a\x00b", b" \r\n\t", b"a\x01b", b"a" * (1048576 + 1)])
def test_invalid_content_rejected(value: bytes) -> None:
    with pytest.raises(APIError):
        decode_document(value)


@pytest.mark.parametrize(
    "source",
    [
        "中文文档与English混排。\n第二行。",
        "# 标题\r\n正文\r单独换行\n",
        '```java\nclass Test {\n  String v = "中文";\n}\n```\n',
        "\ufeff开始🙂e\u0301\n结束",
    ],
)
def test_chunks_map_exactly_to_original_unicode_and_bytes(source: str) -> None:
    data = source.encode()
    parameters = ChunkParameters(size=8, overlap=2)
    chunks = split_document(decode_document(data), parameters)
    assert chunks == split_document(source, parameters)
    assert chunks[0].start_char == chunks[0].start_byte == 0
    assert chunks[-1].end_char == len(source)
    assert chunks[-1].end_byte == len(data)
    for chunk in chunks:
        segment = data[chunk.start_byte : chunk.end_byte]
        assert segment.decode() == source[chunk.start_char : chunk.end_char]
        assert hashlib.sha256(segment).hexdigest() == chunk.content_sha256
    assert len(parameters.fingerprint) == 64
    assert parameters.fingerprint != ChunkParameters(8, 1).fingerprint


def test_blob_and_database_leaf_symlinks_cannot_redirect_writes(tmp_path: Path) -> None:
    target = tmp_path / "outside.txt"
    target.write_bytes(b"outside sentinel")
    storage = SafeStorage(tmp_path / "store")
    key = f"{uuid4().hex}.blob"
    try:
        (tmp_path / "store" / "blobs" / key).symlink_to(target)
        with pytest.raises(StorageFailure):
            storage.write_blob(key, b"replacement")
        assert target.read_bytes() == b"outside sentinel"
    finally:
        storage.close()
    database_root = tmp_path / "bad-database"
    database_root.mkdir()
    (database_root / "metadata.sqlite3").symlink_to(target)
    with pytest.raises(StorageFailure):
        SafeStorage(database_root)
    assert target.read_bytes() == b"outside sentinel"


def test_line_numbers_treat_crlf_cr_lf_without_normalization() -> None:
    chunks = split_document("a\r\n中\rb\nc", ChunkParameters(2, 0))
    assert [(chunk.start_line, chunk.end_line) for chunk in chunks] == [
        (1, 1),
        (1, 2),
        (2, 3),
        (3, 4),
    ]
