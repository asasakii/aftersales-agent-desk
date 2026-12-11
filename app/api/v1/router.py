from fastapi import APIRouter
from app.api.v1 import order, ticket, knowledge, chat, admin
#把两组路由汇总到应用

api_router = APIRouter()
api_router.include_router(order.router)
api_router.include_router(ticket.router)
api_router.include_router(knowledge.router)
api_router.include_router(chat.router)
api_router.include_router(admin.router)