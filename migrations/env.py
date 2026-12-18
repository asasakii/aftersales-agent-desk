import asyncio
from logging.config import fileConfig
from app.core.config import settings
from app.models.base import Base
from app.models.support_review import SupportReview
##############################################
"""ORM对象关系映射 模型类"""
from app.models.order import Order  #SQLAlchemy 就在这时把 orders 登记到 Base 的表结构里
from app.models.knowledge import KnowledgeChunk, KnowledgeDocument
from app.models.ticket import Ticket
from app.models.ticket_log import TicketLog
from app.models.rag_log import RagLog
from app.models.agent_log import AgentRunLog
from app.models.chat import ChatMessage, ChatSession
from app.models.document_parse_task import DocumentParseTask
"""Python 导入这些类时，SQLAlchemy 就会把两张表登记到已有的 Base.metadata 里"""
##############################################
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from alembic import context

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# add your model's MetaData object here
# for 'autogenerate' support
# from myapp import mymodel
# target_metadata = mymodel.Base.metadata

#告诉 Alembic 要连接哪个数据库
config.set_main_option("sqlalchemy.url",settings.database_url)
#告诉 Alembic 要比较哪些模型
target_metadata = Base.metadata

# other values from the config, defined by the needs of env.py,
# can be acquired:
# my_important_option = config.get_main_option("my_important_option")
# ... etc.


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.

    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def include_name(name, type_, parent_names):
    # LangGraph's MySQL saver manages its own tables in setup().
    if type_ == "table":
        return name not in {
            "checkpoint_migrations",
            "checkpoints",
            "checkpoint_blobs",
            "checkpoint_writes",
        }
    return True


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        include_name=include_name,
    )

    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """In this scenario we need to create an Engine
    and associate a connection with the context.

    """

    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""

    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
