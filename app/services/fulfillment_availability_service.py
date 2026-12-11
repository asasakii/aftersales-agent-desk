import httpx

from app.schemas.fulfillment import FulfillmentAvailability
from app.services.inventory_client import InventoryClient
from app.services.oms_client import OmsClient


# 串联 OMS 商品明细与库存查询，核实指定仓库能否满足申请数量。
class FulfillmentAvailabilityService:
    # 接收应用层创建的两个客户端，以及本次服务使用的仓库编号。
    def __init__(
        self,
        oms_client: OmsClient,
        inventory_client: InventoryClient,
        *,
        warehouse_id: str,
    ) -> None:
        # 保存可复用的依赖，后续每次核实按同一仓库范围查询。
        self._oms_client = oms_client
        self._inventory_client = inventory_client
        self._warehouse_id = warehouse_id

    # 先核实原订单和申请数量，再返回只读的库存判断。
    async def check(
        self,
        *,
        order_no: str,
        quantity: int | None,
        sku: str | None = None,
        line_id: str | None = None,
    ) -> FulfillmentAvailability:
        # 没有申请数量时请客户补充。给出的数量必须是正整数。
        if quantity is None:
            return FulfillmentAvailability(status="needs_clarification")
        if type(quantity) is not int or quantity <= 0:
            return FulfillmentAvailability(status="invalid_quantity")

        # 先读取原订单商品行。网络错误或响应校验失败归为 OMS 不可用。
        try:
            order = await self._oms_client.get_order_items(order_no)
        except (httpx.HTTPError, ValueError):
            return FulfillmentAvailability(status="oms_unavailable")

        # 如果 OMS 没有查到订单，或没有返回可用商品行，不能确定要查的 SKU。
        if order is None or not order.items:
            return FulfillmentAvailability(status="order_items_unavailable")

        # 按已提供的商品条件筛选；SKU 和订单行 ID 同时提供时，两者都要符合。
        candidates = [
            item
            for item in order.items
            if (sku is None or item.sku == sku)
            and (line_id is None or item.line_id == line_id)
        ]
        if not candidates:
            return FulfillmentAvailability(status="item_not_found")
        if len(candidates) > 1:
            return FulfillmentAvailability(status="needs_clarification")

        # 只有唯一商品行才能继续。首版按该行购买数量限制申请数量。
        order_line = candidates[0]
        if quantity > order_line.quantity:
            return FulfillmentAvailability(
                status="quantity_exceeds_order",
                order_line=order_line,
            )

        # 使用已确认商品行的 SKU 查指定仓库，区分查询故障和缺少库存记录。
        try:
            stock = await self._inventory_client.get_stock(
                sku=order_line.sku,
                warehouse_id=self._warehouse_id,
            )
        except (httpx.HTTPError, ValueError):
            return FulfillmentAvailability(
                status="inventory_unavailable",
                order_line=order_line,
            )

        if stock is None:
            return FulfillmentAvailability(
                status="inventory_unknown",
                order_line=order_line,
            )

        # 有有效记录时才比较数量。可用量为 0 是明确的库存不足。
        status = (
            "available"
            if stock.available_quantity >= quantity
            else "insufficient_stock"
        )
        return FulfillmentAvailability(
            status=status,
            order_line=order_line,
            stock=stock,
        )