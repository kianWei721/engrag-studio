"""迁移只使用应用显式传入的受控连接，不搜索全局配置。"""

from alembic import context

connection = context.config.attributes.get("connection")
if connection is None:
    raise RuntimeError("迁移必须使用应用传入的受控数据库连接")
context.configure(connection=connection, transactional_ddl=True)
with context.begin_transaction():
    context.run_migrations()
