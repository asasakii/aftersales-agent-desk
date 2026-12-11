from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.oms_order import router
from app.core.oms_database import get_oms_db, oms_engine


# OMS 进程退出时关闭自己的数据库连接池。
@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    try:
        yield
    finally:
        await oms_engine.dispose()


app = FastAPI(title="Order Management Service", lifespan=lifespan)
app.include_router(router)


# 检查 OMS 是否能建立数据库连接并执行一条最小查询。
@app.get("/health/db")
async def database_health_check(db: AsyncSession = Depends(get_oms_db)):
    value = await db.scalar(text("SELECT 1"))
    return {"status": "ok", "database": value}