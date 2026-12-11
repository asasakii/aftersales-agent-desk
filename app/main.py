from fastapi import FastAPI
from app.core.config import settings
import logging
from contextlib import AsyncExitStack, asynccontextmanager

import httpx
from sqlalchemy import text

from app.core.database import AsyncSessionLocal


from app.api.v1.router import api_router
"""把原先导入的 order_router 换成了聚合的路由 from app.api.v1.router import api_route"""

from app.core.exceptions import AppException,app_exception_handler
from app.core.middleware import RequestLoggingMiddleware
from app.agents.checkpoint import open_agent_checkpointer
from app.services.inventory_client import InventoryClient
from app.services.oms_client import OmsClient

logger = logging.getLogger(__name__) #记录程序运行日志
"""
装饰器得到的包装对象有两个方法：
- __aenter__() 负责执行到 yield。
- __aexit__() 在正常退出时负责从 yield 后继续执行。
"""
# 管理 FastAPI 运行期间共享的检查点和上游 HTTP 客户端。
@asynccontextmanager
async def lifespan(app: FastAPI):
    # 配置应用日志，并登记启动期间打开的异步资源。
    logging.basicConfig(level=logging.INFO)
    async with AsyncExitStack() as resources: #统一管理多个异步上下文
        # 保留现有的 MySQL 检查点，用于 Agent 会话状态。
        saver = await resources.enter_async_context(open_agent_checkpointer())

        # 集成关闭时，对外提供明确的空状态。
        oms_client = None
        inventory_client = None

        if settings.fulfillment_enabled:
            # 为 OMS 单独创建 HTTP 客户端，使用 OMS 的地址、超时和连接上限。
            oms_http = await resources.enter_async_context(
                httpx.AsyncClient(
                    base_url=str(settings.oms_base_url),
                    timeout=settings.oms_timeout_seconds,
                    limits=httpx.Limits(max_connections=settings.oms_max_connections),
                )
            )

            # 为库存系统创建独立连接池，使它可以单独配置容量和超时。
            inventory_http = await resources.enter_async_context(
                httpx.AsyncClient(
                    base_url=str(settings.inventory_base_url),
                    timeout=settings.inventory_timeout_seconds,
                    limits=httpx.Limits(
                        max_connections=settings.inventory_max_connections
                    ),
                )
            )

            # 用前面实现的业务客户端封装 HTTP 调用，后续直接调用查单和查库存方法。
            oms_client = OmsClient(oms_http)
            inventory_client = InventoryClient(inventory_http)

        # 初始化结束后统一发布应用级依赖，供后续请求复用。
        app.state.agent_checkpointer = saver
        app.state.oms_client = oms_client
        app.state.inventory_client = inventory_client

        logger.info("Application started")
        try:
            # 把控制权交还给 FastAPI，开始处理请求。
            yield
        finally:
            # 关闭时清空应用引用，随后由退出栈释放连接池和检查点。
            app.state.inventory_client = None
            app.state.oms_client = None
            app.state.agent_checkpointer = None
            logger.info("Application shutting down")

app = FastAPI(title=settings.app_name,debug=settings.debug,lifespan=lifespan)
"""中间件"""
app.add_middleware(RequestLoggingMiddleware)
app.add_exception_handler(AppException,app_exception_handler)

##########################################################
app.include_router(api_router, prefix=settings.api_prefix)
##########################################################
from pathlib import Path
from fastapi.responses import FileResponse #FileResponse 是 FastAPI 提供的文件响应类

ADMIN_PAGE = Path(__file__).resolve().parent / "static" / "admin.html"
#页面路由
@app.get("/admin", include_in_schema=False)
async def admin_page() -> FileResponse:
    return FileResponse(ADMIN_PAGE, media_type="text/html")
    
    
#拆开看，`app` 是你的 FastAPI 应用对象，`.get("/health")` 调用它的 get 方法，得到一个用于注册路由的装饰器。`@` 告诉 Python，把这个装饰器应用到下面的 health 函数上。
@app.get("/health")
def health():
    return {
        "status": "ok",
        "app_name": settings.app_name,
        "debug": settings.debug
    }

@app.get("/health/db")
async def database_health_check():
    async with AsyncSessionLocal() as session:
        result = await session.execute(text("SELECT 1"))
        database = result.scalar_one()
        return {"status": "ok","database": database}

