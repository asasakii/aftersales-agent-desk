from fastapi import APIRouter,Depends
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.database import get_db
from app.core.exceptions import AppException
from app.core.response import ApiResponse, success_response
from app.schemas.ticket import TicketResponse
from app.services.ticket_service import TicketService,CreateTicketRequest

"""用于校验创建资料、构造返回的工单、校验状态更新资料"""
from app.schemas.ticket import CreateTicketRequest,TicketResponse,UpdateTicketStatusRequest
from app.services.ticket_service import TicketService

from app.schemas.ticket import TicketLogResponse

from typing import Literal
from fastapi import APIRouter, Depends, Query
from app.schemas.ticket import TicketListItem
from app.schemas.admin import ChatMessageLogResponse
from app.services.chat_service import ChatService
"""tags=["tickets"] 的意思是：在 FastAPI 自动生成的接口文档里，把这组接口放在 tickets 标题下面。"""
router = APIRouter(prefix="/tickets",tags=["tickets"])


@router.get("", response_model=ApiResponse[list[TicketListItem]])
async def list_tickets(
    status: Literal["open", "in_progress", "resolved", "closed"] | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    tickets = await TicketService(db).list_tickets(
        status=status, limit=limit, offset=offset
    )
    return success_response([
        TicketListItem.model_validate(ticket, from_attributes=True)
        for ticket in tickets
    ])


@router.get("/{ticket_no}", response_model=ApiResponse[TicketResponse])
async def get_ticket(
        ticket_no: str,
        db: AsyncSession = Depends(get_db),
):
    service = TicketService(db)
    ticket = await service.get_by_ticket_no(ticket_no)
    if ticket is None:
        raise AppException(message="Ticket not found", code=404, status_code=404)
    """`from_attributes=True` 让 Pydantic 按字段名读取它的属性"""
    """model_validate 是 Pydantic 的类方法，意思是「按这个模型的字段定义校验输入，并生成一个模型对象」。"""
    data = TicketResponse.model_validate(ticket, from_attributes=True) #从已保存的工单读取响应字段
    return success_response(data=data)
    
@router.post("",response_model=ApiResponse[TicketResponse])  
async def creat_ticket(
    request: CreateTicketRequest, #收到请求后FastAPI自动生成的实例
    db: AsyncSession = Depends(get_db), #同上
):
    service = TicketService(db)
    ticket = await service.create_ticket(request)
    data = TicketResponse.model_validate(ticket,from_attributes=True)
    return success_response(data)

@router.patch("/{ticket_no}/status", response_model=ApiResponse[TicketResponse])
async def update_ticket_status(
        ticket_no: str,
        request: UpdateTicketStatusRequest,
        db: AsyncSession = Depends(get_db),
):
    allowed_statuses={"open", "in_progress", "resolved", "closed"}
    if request.status not in allowed_statuses:
        raise AppException(message="Invalid status", code=400, status_code=400)
    service = TicketService(db)
    ticket = await service.update_status(ticket_no=ticket_no,status=request.status,operator_id=request.operator_id,remark=request.remark)
    if ticket is None:
        raise AppException(message="Ticket not found", code=404, status_code=404)    
    data = TicketResponse.model_validate(ticket, from_attributes=True)
    return success_response(data)
    

@router.get(
    "/{ticket_no}/conversation",
    response_model=ApiResponse[list[ChatMessageLogResponse]],
)
async def get_ticket_conversation(
    ticket_no: str,
    limit: int = Query(default=21, ge=1, le=100),
    before_id: int | None = Query(default=None, ge=1),
    db: AsyncSession = Depends(get_db),
):
    ticket = await TicketService(db).get_by_ticket_no(ticket_no)
    if ticket is None:
        raise AppException(
            message="Ticket not found", code=404, status_code=404
        )

    if ticket.session_id is None:
        return success_response([])

    messages = await ChatService(db).list_session_messages(
        ticket.session_id,
        limit=limit,
        before_id=before_id,
    )
    return success_response([
        ChatMessageLogResponse.model_validate(message, from_attributes=True)
        for message in messages
    ])
      
  
@router.get("/{ticket_no}/logs", response_model = ApiResponse[list[TicketLogResponse]])
async def list_ticket_logs(
    ticket_no: str,
    db: AsyncSession = Depends(get_db),
):
    service = TicketService(db)
    ticket = await service.get_by_ticket_no(ticket_no)
    if ticket is None:
        raise AppException(message="Ticket not found", code=404, status_code=404)
    logs = await service.list_logs(ticket_no)
    data = [
        TicketLogResponse.model_validate(log, from_attributes = True)
        for log in logs
    ]
    return success_response(data)
    

