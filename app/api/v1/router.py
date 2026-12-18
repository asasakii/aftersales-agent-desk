from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPBearer

from app.api.v1 import admin, chat, knowledge, order, support, ticket

optional_token = HTTPBearer(auto_error=False)


# 有账号配置时，旧管理接口只开放给审核员，防止绕过客户侧的订单归属检查。
# 未配置账号的旧版仅用于隔离的本地演示。
def staff_only(credentials=Depends(optional_token)):
    if support.account_config() is not None:
        if not credentials or support.identity(credentials)[0] != "reviewer":
            raise HTTPException(403, "Staff access required")


# 身份来自令牌，后续会话查询和工具调用均不能接受模型指定的用户身份。
def customer_only(request: Request, credentials=Depends(optional_token)):
    if support.account_config() is not None:
        if not credentials:
            raise HTTPException(401, "Missing credential")
        role, user = support.identity(credentials)
        if role != "customer":
            raise HTTPException(403)
        request.state.support_user = user


api_router = APIRouter()
for legacy in (order.router, ticket.router, knowledge.router, admin.router):
    api_router.include_router(legacy, dependencies=[Depends(staff_only)])
api_router.include_router(chat.router, dependencies=[Depends(customer_only)])
api_router.include_router(support.router)
