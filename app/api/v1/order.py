####################################################
#Depends是函数，告诉去哪里拿db；HTTPException是异常类
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import ApiResponse, success_response
from app.schemas.order import OrderResponse
from app.services.order_service import OrderService

from app.schemas.aftersales import AftersalesEligibilityResponse
from app.services.aftersales_rule_service import AftersalesRuleService

from app.schemas.ticket import CreateTicketRequest
from app.services.ticket_service import TicketService

router = APIRouter(prefix="/orders", tags=["order"])

from app.core.exceptions import AppException



#装饰器把get_order注册为GET接口
"""
装饰器的等价形式
decorate = router.get("/{order_no}", response_model=ApiResponse[OrderResponse])
get_order = decorate(get_order)
"""
#（路径模版，关键字参数 参数名=响应模型）
@router.get("/{order_no}", response_model=ApiResponse[OrderResponse])
async def get_order(
    order_no: str,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[OrderResponse]:
    service = OrderService(db)#创建一个实例
    order = await service.get_by_order_no(order_no)

    if order is None:
        # raise HTTPException(status_code=404, detail="Order not found")
        raise AppException(message="Order not found", code=404, status_code=404)
    #创建对象时，`BaseModel` 收集这些关键字参数，按名字找到对应字段，再按类型校验。
    data = OrderResponse(
        id=order.id,
        order_no=order.order_no,
        user_id=order.user_id,
        platform=order.platform,
        country=order.country,
        currency=order.currency,
        total_amount=order.total_amount,
        payment_status=order.payment_status,
        fulfillment_status=order.fulfillment_status,
        logistics_status=order.logistics_status,
        shipped_at=order.shipped_at,
        delivered_at=order.delivered_at,
        created_at=order.created_at,
    )
    return success_response(data)
####################################################
@router.get("/{order_no}/aftersales-eligibility",response_model=ApiResponse[AftersalesEligibilityResponse],)
async def get_aftersales_eligibility(
    order_no: str,
    db: AsyncSession = Depends(get_db),
):
    service = OrderService(db)
    order = await service.get_by_order_no(order_no)
    if order is None:
        raise AppException(message="Order not found", code=404, status_code=404)
    result = AftersalesRuleService().evaluate(order)
    
    #初始化工单号并判断是否需要人工审核
    ticket_no: str | None = None
    if result["requires_human_review"]:
        issue_type = "resend" if result["resendable"] else "other" 
        """可以补发就选"resend"，其余需要人工审核的订单用 "other"`"""
        ticket_service = TicketService(db)
        existing_ticket = await ticket_service.get_open_ticket_by_order_and_issue(order_no, issue_type)
        if existing_ticket is not None:
            ticket_no = existing_ticket.ticket_no
        else:
            request = CreateTicketRequest(
                user_id = order.user_id,
                order_no = order.order_no,
                session_id = None,
                issue_type = issue_type,
                title = f"订单 {order.order_no} 需要人工审核",
                description = "；".join(result["reasons"]),
                priority = "medium",
                source = "api",
            )
            ticket = await ticket_service.create_ticket(request)
            ticket_no = ticket.ticket_no

    
    data = AftersalesEligibilityResponse(ticket_no=ticket_no,order_no=order.order_no, **result)
    return success_response(data)
