import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings
from app.models.inventory_stock import InventoryBase


# 使用 alembic_inventory.ini 的日志配置，输出迁移进度。
config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# 从原来的 .env 读取库存连接地址，直接交给 SQLAlchemy。
# 直接传 URL 可以保留密码中用于 URL 编码的百分号。
configured_url = settings.inventory_database_url
if configured_url is None:
    raise RuntimeError("请先在 .env 中配置 INVENTORY_DATABASE_URL")

database_url = configured_url.get_secret_value()

# 只读取库存模型登记的表，用于 Alembic 自动比较。
target_metadata = InventoryBase.metadata


# 离线模式输出 SQL，供需要预览迁移语句时使用。
def run_migrations_offline() -> None:
    context.configure(
        url=database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


# 在给定的数据库连接上比较模型或执行迁移。
def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
    )

    with context.begin_transaction():
        context.run_migrations()


# 在线模式连接库存 MySQL，并在迁移结束后释放连接。
async def run_async_migrations() -> None:
    engine = create_async_engine(
        database_url,
        poolclass=pool.NullPool,
    )

    try:
        async with engine.connect() as connection:
            # 让同步的 Alembic 迁移函数使用这条异步数据库连接。
            await connection.run_sync(do_run_migrations)
    finally:
        await engine.dispose()


# 根据命令是否带 --sql，选择预览 SQL 或在线运行。
if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_async_migrations())