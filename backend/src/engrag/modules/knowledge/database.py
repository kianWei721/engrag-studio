"""SQLite 连接与版本迁移；每个操作独立 Session，不共享事务状态。"""

import sqlite3
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from engrag.modules.knowledge.storage import SafeStorage


class Database:
    def __init__(self, storage: SafeStorage) -> None:
        self.storage = storage
        self.engine = create_engine(
            "sqlite+pysqlite://",
            creator=self._connect,
            poolclass=NullPool,
            echo=False,
            hide_parameters=True,
        )

        @event.listens_for(self.engine, "connect")
        def configure(connection, record) -> None:
            # Python 3.12 非遗留事务模式，使 DDL、读取及写入都处于明确事务中。
            connection.autocommit = True
            try:
                cursor = connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.execute("PRAGMA busy_timeout=5000")
                cursor.execute("PRAGMA synchronous=FULL")
                cursor.close()
            finally:
                connection.autocommit = False

        self.sessions = sessionmaker(self.engine, expire_on_commit=False, autoflush=False)

    def _connect(self) -> sqlite3.Connection:
        path = self.storage.verify_database_path()
        return sqlite3.connect(path, check_same_thread=False, timeout=5, autocommit=False)

    def migrate(self) -> None:
        configuration = Config()
        configuration.set_main_option(
            "script_location", str(Path(__file__).resolve().parents[2] / "migrations")
        )
        with self.engine.begin() as connection:
            configuration.attributes["connection"] = connection
            command.upgrade(configuration, "head")

    def close(self) -> None:
        self.engine.dispose()
