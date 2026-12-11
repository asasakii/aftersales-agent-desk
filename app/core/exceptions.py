#异常和处理函数
import fastapi
from fastapi import Request

from fastapi.responses import JSONResponse

from app.core.request_context import get_trace_id

#异常类
class AppException(Exception): # Python 的异常类已经规定了 str(异常对象) 怎么生成文字
    def __init__(self, message: str, code: int = 400, status_code:int = 400):
        super().__init__(message)#将message的值初始化到父类
        self.message = message
        self.code = code
        self.status_code = status_code
                                #当前HTTP请求        异常实例
async def app_exception_handler(request: Request, exc: AppException) -> JSONResponse:
    body = {
        "code": exc.code,
        "message": exc.message,
        "data": None,
        "trace_id": get_trace_id()
    }
    return JSONResponse(status_code=exc.status_code, content=body)

