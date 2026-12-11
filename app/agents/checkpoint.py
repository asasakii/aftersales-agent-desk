from collections.abc import AsyncIterator
#AsyncIterator[AsyncMySaver] 表示函数体通过 yield 交出一个 AsyncMySaver 对象。
from contextlib import asynccontextmanager
#装饰器 让这个带 yield 的异步函数open_agent_checkpointer() 能用 async with 调用
from langgraph.checkpoint.mysql.asyncmy import AsyncMySaver
#AsyncMySaver.from_conn_string(...) 根据连接地址准备一个 MySQL 检查点组件

from app.core.config import settings


"""
main.py
应用启动   → 代码把 saver 存进 app.state

收到请求   → 框架fastapi把应用放进本次请求的 scope

app/api/v1/chat.py
执行路由   → 代码通过 http_request.app.state 取出 saver
"""
@asynccontextmanager
async def open_agent_checkpointer() -> AsyncIterator[AsyncMySaver]:
    async with AsyncMySaver.from_conn_string(settings.database_url) as saver: #执行到 yield saver 时，更外面的 as saver 得到可用对象
        #await saver.setup() 等 MySQL 检查点表准备好。
        await saver.setup()
        yield saver