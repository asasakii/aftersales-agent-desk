from typing import Literal

from pydantic import BaseModel

from app.schemas.inventory import InventoryStock
from app.schemas.oms import OmsOrderLine


# 定义只读库存核实的结果，供售后 Agent 按状态决定下一步。
class FulfillmentAvailability(BaseModel):
    # 用固定状态区分客户需补充、上游故障、库存未知和库存结论。
    status: Literal[
        "needs_clarification",
        "invalid_quantity",
        "order_items_unavailable",
        "oms_unavailable",
        "item_not_found",
        "quantity_exceeds_order",
        "inventory_unknown",
        "inventory_unavailable",
        "available",
        "insufficient_stock",
    ]

    # 确认了商品行才填订单行。取得有效库存记录才填库存。
    order_line: OmsOrderLine | None = None
    stock: InventoryStock | None = None