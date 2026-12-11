from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.oms_database import get_oms_db
from app.models.oms_order import OmsOrder
from app.schemas.oms import OmsOrderItems, OmsOrderLine


router = APIRouter(prefix="/oms/orders", tags=["oms"])


# 根据订单号查询 OMS 商品行，返回与现有客户端一致的响应结构。
@router.get("/{order_no}/items", response_model=OmsOrderItems)
async def get_order_items(
    order_no: str,
    db: AsyncSession = Depends(get_oms_db),
) -> OmsOrderItems:
    # 按业务订单号查订单头，并显式加载它的商品行。
    statement = (
        select(OmsOrder)
        .options(selectinload(OmsOrder.items))
        .where(OmsOrder.order_no == order_no)
    )
    order = await db.scalar(statement)

    # 对照查询到的实际订单号，延续原接口的精确匹配语义。
    if order is None or order.order_no != order_no:
        raise HTTPException(status_code=404, detail="Order not found")

    # 按库内商品行 ID 固定输出顺序，只返回契约需要的字段。
    ordered_items = sorted(order.items, key=lambda item: item.id)
    return OmsOrderItems(
        order_no=order.order_no,
        items=[
            OmsOrderLine(line_id=item.line_id, sku=item.sku, quantity=item.quantity)
            for item in ordered_items
        ],
    )