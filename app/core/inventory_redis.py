# AsyncIterator 是标准库提供的类型标注。
# 这里用它说明：下面的异步生成器通过 yield 交出 Redis 实例。
from collections.abc import AsyncIterator

# asynccontextmanager 是标准库提供的装饰器。
# 它让一个包含 yield 的异步函数可以用在 async with 语句中。
from contextlib import asynccontextmanager

# Path 是标准库提供的路径类，用 / 拼接目录和文件名。
from pathlib import Path

# Field 用来给配置字段增加校验规则。
# SecretStr 用来包装敏感字符串，在 print 或 repr 中遮盖它的内容。
from pydantic import Field, SecretStr

# BaseSettings 是读取环境变量和 .env 的配置基类。
# SettingsConfigDict 用来声明读取配置的方式。
from pydantic_settings import BaseSettings, SettingsConfigDict

# Redis 是 redis-py 提供的异步客户端类，GET、PING 等网络操作可以 await。
from redis.asyncio import Redis


# 定义库存服务所需的 Redis 连接配置。
class InventoryRedisSettings(BaseSettings):
    # 指定 Pydantic Settings 从哪里读配置，以及怎么处理配置文件。
    model_config = SettingsConfigDict(
        # __file__ 表示当前 Python 文件。
        # resolve() 得到绝对路径，parents[2] 向上找到项目根目录。
        # 对于位于 app/core 下的模块，最终读取的是项目根目录的 .env。
        env_file=Path(__file__).resolve().parents[2] / ".env",

        # 按 UTF-8 读取 .env 文件。
        env_file_encoding="utf-8",

        # .env 可能还有 MySQL 等其他配置。这个类只读取自己声明的字段。
        extra="ignore",
    )

    # 对应的环境变量名是 INVENTORY_REDIS_URL。
    # 没有提供该字段或给了空字符串时，创建配置对象会报校验错误。
    # URL 可能含有认证信息，因此用 SecretStr 遮盖它的显示值。
    inventory_redis_url: SecretStr = Field(min_length=1)


# 提供一个供 async with 使用的 Redis 客户端，并负责退出时清理。
@asynccontextmanager
async def open_inventory_redis() -> AsyncIterator[Redis]:
    # 进入 async with 时，读取环境变量和 .env，并校验必填字段。
    # 如果两处都配置了 INVENTORY_REDIS_URL，环境变量优先。
    settings = InventoryRedisSettings()

    # 按 Redis URL 创建异步客户端对象和它使用的连接池。
    # 创建对象时通常还没连到 Redis，第一次执行命令时才实际连接。
    client = Redis.from_url(
        # 取出真实 URL 交给 Redis 客户端，例如 redis://127.0.0.1:16379/0。
        # get_secret_value() 得到的是未遮盖的字符串，应避免写进日志。
        settings.inventory_redis_url.get_secret_value(),

        # 将 Redis 返回的文本字节解码成 Python str。
        # 例如 GET 得到 "3"，而不是 b"3"。若要算术，还需转成 int。
        decode_responses=True,

        # 建立 Redis 网络连接时，最多等待 2 秒。
        socket_connect_timeout=2.0,

        # 已连接后，给 Redis 命令的网络读写设置 2 秒超时。
        socket_timeout=2.0,
    )

    try:
        # 把客户端交给 async with 的 as 变量，然后暂停在这里。
        # 此时调用方开始执行 async with 内部的代码，可以用它发 Redis 命令。
        yield client
    finally:
        # 调用方离开 async with 时回到这里。
        # 正常退出或块内抛出异常，都会关闭客户端及其连接池。
        await client.aclose()