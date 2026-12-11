from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.inventory import router
from app.core.inventory_database import get_inventory_db, inventory_engine


# 管理库存进程的连接池，服务退出时释放连接。
@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    try:
        yield
    finally:
        await inventory_engine.dispose()


app = FastAPI(title="Inventory Service", lifespan=lifespan)
app.include_router(router)


# 检查库存服务能否连接自己的数据库并执行最小查询。
@app.get("/health/db")
async def database_health_check(db: AsyncSession = Depends(get_inventory_db)):
    value = await db.scalar(text("SELECT 1"))
    return {"status": "ok", "database": value}