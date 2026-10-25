"""文档接入的六表结构；原文、派生范围和处理意图分离。"""

from alembic import op

revision = "0001_documents"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    statements = [
        """CREATE TABLE knowledge_bases (
            id VARCHAR(36) PRIMARY KEY NOT NULL, name VARCHAR(120) NOT NULL,
            name_key VARCHAR(240) UNIQUE NOT NULL,
            corpus_revision INTEGER NOT NULL DEFAULT 0, created_at VARCHAR(40) NOT NULL
        )""",
        """CREATE TABLE documents (
            id VARCHAR(36) PRIMARY KEY NOT NULL,
            knowledge_base_id VARCHAR(36) NOT NULL REFERENCES knowledge_bases(id),
            source_key VARCHAR(240) NOT NULL, source_name VARCHAR(240) NOT NULL,
            current_revision_id VARCHAR(36), created_at VARCHAR(40) NOT NULL,
            CONSTRAINT uq_document_source UNIQUE(knowledge_base_id, source_key),
            CONSTRAINT fk_document_current_revision FOREIGN KEY(id,current_revision_id)
                REFERENCES document_revisions(document_id,id) DEFERRABLE INITIALLY DEFERRED
        )""",
        """CREATE TABLE document_revisions (
            id VARCHAR(36) PRIMARY KEY NOT NULL,
            document_id VARCHAR(36) NOT NULL REFERENCES documents(id),
            content_sha256 VARCHAR(64) NOT NULL CHECK(length(content_sha256)=64),
            blob_key VARCHAR(37) UNIQUE NOT NULL, source_name VARCHAR(240) NOT NULL,
            byte_length INTEGER NOT NULL CHECK(byte_length>0),
            char_length INTEGER NOT NULL CHECK(char_length>0), created_at VARCHAR(40) NOT NULL,
            CONSTRAINT uq_revision_content UNIQUE(document_id,content_sha256),
            CONSTRAINT uq_revision_owner UNIQUE(document_id,id)
        )""",
        """CREATE TABLE chunk_sets (
            id VARCHAR(36) PRIMARY KEY NOT NULL,
            revision_id VARCHAR(36) NOT NULL REFERENCES document_revisions(id),
            splitter_fingerprint VARCHAR(64) NOT NULL, algorithm VARCHAR(80) NOT NULL,
            parameters_json VARCHAR(512) NOT NULL,
            chunk_count INTEGER NOT NULL CHECK(chunk_count>0),
            created_at VARCHAR(40) NOT NULL,
            CONSTRAINT uq_chunkset_parameters UNIQUE(revision_id,splitter_fingerprint),
            CONSTRAINT uq_chunkset_revision UNIQUE(id,revision_id)
        )""",
        """CREATE TABLE chunks (
            id VARCHAR(36) PRIMARY KEY NOT NULL, chunk_set_id VARCHAR(36) NOT NULL,
            revision_id VARCHAR(36) NOT NULL REFERENCES document_revisions(id),
            ordinal INTEGER NOT NULL, start_char INTEGER NOT NULL, end_char INTEGER NOT NULL,
            start_byte INTEGER NOT NULL, end_byte INTEGER NOT NULL,
            start_line INTEGER NOT NULL, end_line INTEGER NOT NULL,
            content_sha256 VARCHAR(64) NOT NULL,
            CONSTRAINT uq_chunk_ordinal UNIQUE(chunk_set_id,ordinal),
            CONSTRAINT fk_chunk_owned_revision FOREIGN KEY(chunk_set_id,revision_id)
                REFERENCES chunk_sets(id,revision_id),
            CHECK(start_char>=0 AND end_char>start_char AND start_byte>=0 AND end_byte>start_byte)
        )""",
        """CREATE TABLE import_attempts (
            id VARCHAR(36) PRIMARY KEY NOT NULL,
            knowledge_base_id VARCHAR(36) NOT NULL REFERENCES knowledge_bases(id),
            source_name VARCHAR(240) NOT NULL, content_sha256 VARCHAR(64) NOT NULL,
            planned_blob_key VARCHAR(37) NOT NULL,
            state VARCHAR(20) NOT NULL
                CHECK(state IN ('processing','ready','failed','interrupted')),
            error_code VARCHAR(80), artifact_state VARCHAR(32) NOT NULL DEFAULT 'none',
            revision_id VARCHAR(36) REFERENCES document_revisions(id),
            chunk_set_id VARCHAR(36) REFERENCES chunk_sets(id),
            revision_reused INTEGER NOT NULL DEFAULT 0, head_changed INTEGER NOT NULL DEFAULT 0,
            created_at VARCHAR(40) NOT NULL, updated_at VARCHAR(40) NOT NULL
        )""",
    ]
    for statement in statements:
        op.execute(statement)
    for table, column in (
        ("documents", "knowledge_base_id"),
        ("document_revisions", "document_id"),
        ("chunk_sets", "revision_id"),
        ("chunks", "chunk_set_id"),
        ("import_attempts", "knowledge_base_id"),
    ):
        op.create_index(f"ix_{table}_{column}", table, [column])
    for table in ("document_revisions", "chunk_sets", "chunks"):
        for operation in ("UPDATE", "DELETE"):
            op.execute(
                f"CREATE TRIGGER immutable_{table}_{operation.lower()} "
                f"BEFORE {operation} ON {table} "
                "BEGIN SELECT RAISE(ABORT, 'immutable source record'); END"
            )


def downgrade() -> None:
    # 仅供显式迁移调用；应用从不自动执行降级，原文文件不随降级删除。
    for table in ("document_revisions", "chunk_sets", "chunks"):
        for operation in ("update", "delete"):
            op.execute(f"DROP TRIGGER immutable_{table}_{operation}")
    op.execute("UPDATE documents SET current_revision_id=NULL")
    for table in (
        "import_attempts",
        "chunks",
        "chunk_sets",
        "document_revisions",
        "documents",
        "knowledge_bases",
    ):
        op.drop_table(table)
