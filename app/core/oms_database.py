from collections.abc import AsyncIterator
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine


# 本机开发共用项目根目录的 .env；OMS 只读取自己的配置字段。
class OmsDatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[2] / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # 使用 OMS 自己的连接地址。SecretStr 会遮盖配置对象里的密码。
    oms_database_url: SecretStr = Field(min_length=1)


oms_settings = OmsDatabaseSettings()

# 连接池只指向 OMS 库。借连接前先检查它是否仍然可用。
oms_engine = create_async_engine(
    oms_settings.oms_database_url.get_secret_value(),
    pool_pre_ping=True,
)
OmsSessionLocal = async_sessionmaker(oms_engine, expire_on_commit=False)


# 每个请求使用独立的数据库会话，请求结束后释放会话。
async def get_oms_db() -> AsyncIterator[AsyncSession]:
    async with OmsSessionLocal() as session:
        yield session