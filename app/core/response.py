from typing import TypeVar,Generic #创建一个待指定类型。让类可以接收这个类型
from pydantic import BaseModel

T = TypeVar("T")

#这里 BaseModel 完成了按字段接收参数和初始化对象的工作
class ApiResponse(BaseModel,Generic[T]):
    code:int = 0
    message:str = "success"
    data:T|None = None

def success_response(data: T|None = None) -> ApiResponse[T]:
    return ApiResponse(data=data)
