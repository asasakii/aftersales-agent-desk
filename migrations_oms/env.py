import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings
from app.models.oms_order import OmsBase


# 读取 alembic_oms.ini 中的日志设置，让终端显示迁移进度。
config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# 从原来的 .env 读取 OMS 连接地址，并直接交给 SQLAlchemy。
# 这样 URL 编码密码里的百分号会原样留在连接字符串中。
configured_url = settings.oms_database_url
if configured_url is None:
    raise RuntimeError("请先在 .env 中配置 OMS_DATABASE_URL")

database_url = configured_url.get_secret_value()

# 自动生成迁移时，只比较 OMS 模型登记的表。
target_metadata = OmsBase.metadata


# 离线模式只生成 SQL，适用于 upgrade head --sql。
def run_migrations_offline() -> None:
    context.configure(
        url=database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


# 使用当前数据库连接，让 Alembic 比较模型或执行迁移脚本。
def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
    )

    with context.begin_transaction():
        context.run_migrations()


# 在线模式连接 OMS 的 MySQL 库，迁移结束后释放连接资源。
async def run_async_migrations() -> None:
    engine = create_async_engine(
        database_url,
        poolclass=pool.NullPool,
    )

    try:
        async with engine.connect() as connection:
            # Alembic 的迁移函数是同步接口，由异步连接适配给它使用。
            await connection.run_sync(do_run_migrations)
    finally:
        await engine.dispose()


# 根据命令是否传入 --sql，选择输出 SQL 或连接数据库执行。
if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_async_migrations())