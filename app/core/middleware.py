#str(uuid4())生成一个随机uuid并转化为字符串
from uuid import uuid4
#继承后会处理http请求。
from starlette.middleware.base import BaseHTTPMiddleware,RequestResponseEndpoint
#Starlette 是 FastAPI 使用的第三方包
from starlette.requests import Request
from starlette.responses import Response

#项目里的 ContextVar 实例
from app.core.request_context import trace_id_context

import logging #日志模块
import time #time.perf_counter()返回秒单位计时


logger = logging.getLogger(__name__) #获取以当前模块命名的日志记录器

#基类写了call方法，会调用dispatch函数
"""给每个 HTTP 请求分配追踪编号、记录处理耗时，并把编号放回响应头"""
class RequestLoggingMiddleware(BaseHTTPMiddleware):
    async def dispatch(
            self,
            request: Request, #request 是 Starlette 创建的，然后作为实参传给 dispatch
            call_next: RequestResponseEndpoint,#接受基类框架传来的call_next函数
    ) -> Response:
        trace_id = request.headers.get("X-Trace-Id") or str(uuid4()) #X-Trace-Id是客户发的请求头
        token = trace_id_context.set(trace_id)
        try:
            started_at = time.perf_counter()
            response = await call_next(request)
            duration_ms = (time.perf_counter() - started_at) * 1000
            response.headers["X-Trace-Id"] = trace_id
            logger.info(f"Request completed | trace_id = {trace_id} | method = {request.method} | path = {request.url.path} | status_code={response.status_code} | duration_ms = {duration_ms:.2f} ms")
            return response #退出前要先执行finally
            """
            返回给Starlette的BaseHTTPMiddleware.__call__
                response = await self.dispatch_func(request, call_next)
            左边的 response 就是你刚返回的对象，例如已经加上 X-Trace-Id 的 404 响应。
            接着，`call` 会调用这个响应对象，通过 send 把状态码、响应头和响应体发给外层。
            最终由 Uvicorn 把 HTTP 响应发回 curl
                await response(scope, receive, send)
            `Response` 对象实现了 __call__，所以可以像函数一样调用。
            调用时，框架传入 send 这个函数。
            `Response` 会通过它先交出状态码和响应头，再交出响应体。Starlette 通过 send 函数把响应交给 Uvicorn
            最终，Uvicorn 把这些内容通过网络连接发给 curl
            """
        finally:
            trace_id_context.reset(token) #清理



