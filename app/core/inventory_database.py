from collections.abc import AsyncIterator
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine


# 从项目根目录的 .env 加载库存服务自己的连接配置。
class InventoryDatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[2] / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # 库存服务启动需要这个地址。读取配置对象时，密码会被遮盖。
    inventory_database_url: SecretStr = Field(min_length=1)


inventory_settings = InventoryDatabaseSettings()

# 初始化库存引擎。连接池借出连接前会检查它是否仍然可用。
inventory_engine = create_async_engine(
    inventory_settings.inventory_database_url.get_secret_value(),
    pool_pre_ping=True,
)
InventorySessionLocal = async_sessionmaker(
    inventory_engine,
    expire_on_commit=False,
)


# 为一次 HTTP 请求提供独立的库存数据库会话，请求结束后关闭。
async def get_inventory_db() -> AsyncIterator[AsyncSession]:
    async with InventorySessionLocal() as session:
        yield session