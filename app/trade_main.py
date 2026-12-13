from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request

from app.api.v1.trade import router
from app.core.inventory_redis import open_inventory_redis
from app.core.trade import TradeSettings


# 管理交易服务启动和退出时的资源生命周期。
@asynccontextmanager
async def lifespan(
    app: FastAPI,
) -> AsyncIterator[None]:

    # 服务启动时统一读取活动配置和用户认证信息。
    app.state.settings = TradeSettings()

    # 为整个交易进程创建一个 Redis 客户端。
    # 后续不同购买请求复用其连接池。
    async with open_inventory_redis() as redis:

        app.state.redis = redis

        # 暂停生命周期函数，交给 FastAPI 开始接收 HTTP 请求。
        yield

    # 服务退出时，open_inventory_redis 自动关闭 Redis 连接池。


# 创建独立的交易服务实例。
app = FastAPI(
    title="Flash Sale Trade API",
    lifespan=lifespan,
)

# 注册正式秒杀购买路由。
app.include_router(router)


# 供 Docker 检查交易服务和 Redis 是否能够正常通信。
@app.get("/health")
async def health(request: Request) -> dict[str, bool]:

    return {
        "redis": await request.app.state.redis.ping()
    }