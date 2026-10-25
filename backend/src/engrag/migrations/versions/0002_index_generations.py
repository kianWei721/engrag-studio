"""增加索引生命周期；已有原文版本和分块表不重建。"""

from alembic import op

revision = "0002_index_generations"
down_revision = "0001_documents"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE documents ADD COLUMN is_deleted INTEGER NOT NULL DEFAULT 0 "
        "CHECK(is_deleted IN (0,1))"
    )
    op.execute("""CREATE TABLE index_generations (
        id VARCHAR(36) PRIMARY KEY NOT NULL,
        knowledge_base_id VARCHAR(36) NOT NULL REFERENCES knowledge_bases(id),
        state VARCHAR(20) NOT NULL CHECK(state IN ('building','ready','published','superseded',
            'failed','interrupted','gc_pending','collected','stale')),
        corpus_revision INTEGER NOT NULL,
        base_generation_id VARCHAR(36) REFERENCES index_generations(id),
        fingerprint VARCHAR(64) NOT NULL, embedding_fingerprint VARCHAR(64) NOT NULL,
        embedding_json TEXT NOT NULL, pipeline_json TEXT NOT NULL, snapshot_json TEXT NOT NULL,
        collection_name VARCHAR(100) NOT NULL, dimension INTEGER NOT NULL CHECK(dimension>0),
        expected_points INTEGER NOT NULL DEFAULT 0 CHECK(expected_points>=0),
        point_manifest_hash VARCHAR(64),
        created_at VARCHAR(40) NOT NULL, updated_at VARCHAR(40) NOT NULL,
        CONSTRAINT uq_generation_owner UNIQUE(knowledge_base_id,id))""")
    op.execute("""CREATE TABLE index_builds (
        id VARCHAR(36) PRIMARY KEY NOT NULL,
        knowledge_base_id VARCHAR(36) NOT NULL REFERENCES knowledge_bases(id),
        generation_id VARCHAR(36) NOT NULL REFERENCES index_generations(id),
        state VARCHAR(20) NOT NULL CHECK(state IN ('building','ready','published',
            'failed','interrupted','stale')),
        attempts INTEGER NOT NULL DEFAULT 0, error_code VARCHAR(80),
        created_at VARCHAR(40) NOT NULL, updated_at VARCHAR(40) NOT NULL)""")
    op.execute("""CREATE TABLE active_indexes (
        knowledge_base_id VARCHAR(36) PRIMARY KEY NOT NULL REFERENCES knowledge_bases(id),
        generation_id VARCHAR(36) NOT NULL UNIQUE,
        CONSTRAINT fk_active_owner FOREIGN KEY(knowledge_base_id,generation_id)
        REFERENCES index_generations(knowledge_base_id,id))""")
    op.create_index(
        "ix_index_generations_knowledge_base_id", "index_generations", ["knowledge_base_id"]
    )
    op.create_index("ix_index_generations_fingerprint", "index_generations", ["fingerprint"])
    op.create_index("ix_index_builds_knowledge_base_id", "index_builds", ["knowledge_base_id"])
    op.execute("""CREATE TRIGGER immutable_generation_identity BEFORE UPDATE OF
        knowledge_base_id,corpus_revision,base_generation_id,fingerprint,embedding_fingerprint,
        embedding_json,pipeline_json,snapshot_json,collection_name,dimension,created_at
        ON index_generations BEGIN SELECT RAISE(ABORT,'immutable generation identity'); END""")
    op.execute("""CREATE TRIGGER immutable_generation_manifest BEFORE UPDATE OF
        expected_points,point_manifest_hash ON index_generations
        WHEN OLD.state NOT IN ('building','failed','interrupted')
        BEGIN SELECT RAISE(ABORT,'immutable generation manifest'); END""")
    op.execute("""CREATE TRIGGER immutable_generation_delete BEFORE DELETE ON index_generations
        BEGIN SELECT RAISE(ABORT,'retain generation audit'); END""")


def downgrade() -> None:
    for name in (
        "immutable_generation_identity",
        "immutable_generation_manifest",
        "immutable_generation_delete",
    ):
        op.execute(f"DROP TRIGGER {name}")
    for name in ("active_indexes", "index_builds", "index_generations"):
        op.drop_table(name)
    op.execute("ALTER TABLE documents DROP COLUMN is_deleted")
