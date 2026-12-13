import asyncio
import sys
from uuid import UUID

from sqlalchemy import select

from app.core.oms_database import OmsSessionLocal, oms_engine
from app.models.oms_order import OmsOrder, OmsOrderItem, OmsSaleOrder


# 仅供本机开发者查单。最多等待 40 秒，覆盖一次正常的消息重新认领。
async def show(key: UUID) -> None:
    query = (
        select(OmsOrder.order_no, OmsOrder.user_id, OmsOrderItem.sku,
               OmsOrderItem.quantity, OmsSaleOrder.status, OmsSaleOrder.expires_at)
        .select_from(OmsSaleOrder)
        .join(OmsOrder, OmsOrder.id == OmsSaleOrder.order_id)
        .join(OmsOrderItem, OmsOrderItem.order_id == OmsOrder.id)
        .where(OmsSaleOrder.request_id == key)
    )
    try:
        for _ in range(40):
            # 每轮使用新事务，以便看见消费者刚刚提交的订单。
            async with OmsSessionLocal() as db:
                row = (await db.execute(query)).mappings().one_or_none()
            if row is not None:
                print(dict(row))
                return
            await asyncio.sleep(1)
        raise SystemExit("Order not found yet. Check sale-worker and inventory logs.")
    finally:
        await oms_engine.dispose()


# 参数取自购买接口返回的 request_id，不是客户端 Idempotency-Key。
if __name__ == "__main__":
    asyncio.run(show(UUID(sys.argv[1])))
