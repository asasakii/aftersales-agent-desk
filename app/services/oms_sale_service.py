import asyncio
import logging
from uuid import UUID

import httpx
from sqlalchemy import func, select
from sqlalchemy.dialects.mysql import insert
from sqlalchemy.exc import SQLAlchemyError

from app.core.oms_database import OmsSessionLocal
from app.models.oms_order import OmsOrder, OmsOrderItem, OmsSaleOrder
from app.schemas.inventory import ReservationSnapshot, ReserveInventoryResponse

logger = logging.getLogger(__name__)


# 按原购买编号读取实时状态。HTTP 出错时保留消息或待处理订单。
async def snapshot(http: httpx.AsyncClient, key: UUID) -> ReservationSnapshot:
    response = await http.get(f"reservations/{key}")
    response.raise_for_status()
    state = ReservationSnapshot.model_validate_json(response.content)
    if state.request_id != key:
        raise ValueError("Unexpected reservation ID")
    return state


# 使用 MySQL 的 UTC 时间避免本机时区影响。库存确认不代表支付成功。
async def order_state(db, state: ReservationSnapshot) -> str:
    if state.status != "reserved" or state.expires_at is None:
        raise ValueError("Expected a timed reservation")
    if state.settlement_status == "confirmed":
        return "stock_confirmed"
    if state.settlement_status == "released":
        return "cancelled"
    expired = await db.scalar(select(func.utc_timestamp(6) >= state.expires_at))
    return "cancelled" if expired else "pending_payment"


# 在 ACK 之前执行。首次建单和重复投递使用完全相同的业务订单号。
async def create_sale_order(
    http: httpx.AsyncClient, result: ReserveInventoryResponse, buyer: str
) -> str | None:
    # 库存明确拒绝由原有回补机制处理。不得为拒绝请求生成订单。
    if result.status != "reserved":
        return None
    if not buyer.strip() or len(buyer) > 64:
        raise ValueError("Invalid buyer")
    state = await snapshot(http, result.request_id)
    if (state.model_dump(exclude={"expires_at", "settlement_status"}) != result.model_dump()
            or not state.admission_stream_id):
        raise ValueError("Reservation scope mismatch")

    # 业务订单号可从回执确定性计算。数据库唯一键负责串行化同一请求。
    number = "FS" + result.request_id.hex
    async with OmsSessionLocal.begin() as db:
        status = await order_state(db, state)
        if status == "pending_payment":
            # 已有订单时不覆盖买家。并发请求等待首个事务完成。
            stmt = insert(OmsOrder).values(order_no=number, user_id=buyer)
            await db.execute(stmt.on_duplicate_key_update(id=OmsOrder.id))
        order = await db.scalar(
            select(OmsOrder).where(OmsOrder.order_no == number).with_for_update()
        )
        if order is None:
            # 消息过晚，不能给已释放或已确认的库存新建待支付订单。
            return None
        if order.order_no != number or order.user_id != buyer:
            raise ValueError("Order identity mismatch")

        # 锁定扩展记录，核对同一请求从未被换仓、换货或换活动。
        sale = await db.get(OmsSaleOrder, result.request_id, with_for_update=True)
        lines = (await db.scalars(
            select(OmsOrderItem).where(OmsOrderItem.order_id == order.id)
        )).all()
        source = dict(order_id=order.id, tenant_id=result.tenant_id,
                      campaign_id=result.campaign_id, warehouse_id=result.warehouse_id,
                      admission_stream_id=result.admission_stream_id)
        if sale is not None:
            if (any(getattr(sale, k) != v for k, v in source.items())
                    or len(lines) != 1 or lines[0].sku != result.sku
                    or lines[0].quantity != 1 or lines[0].line_id != "1"):
                raise ValueError("Order replay mismatch")
            # 终态不可因迟到消息重新变成待支付。
            if sale.status == "pending_payment":
                sale.status = status
            return number

        if lines or status != "pending_payment":
            raise ValueError("Unexpected existing OMS order")
        # 三张表同事务提交。若排队等锁期间已到期，回滚订单头。
        if await order_state(db, state) != "pending_payment":
            raise ValueError("Expired while creating order")
        db.add(OmsOrderItem(order_id=order.id, line_id="1", sku=result.sku, quantity=1))
        db.add(OmsSaleOrder(request_id=result.request_id, status=status,
                            expires_at=state.expires_at, **source))
    return number


# 以主键分页，避免前一批未到期的订单一直挡住后面的订单。
async def reconcile_once(http: httpx.AsyncClient) -> None:
    cursor = None
    while True:
        query = select(OmsSaleOrder.request_id).where(OmsSaleOrder.status == "pending_payment")
        if cursor is not None:
            query = query.where(OmsSaleOrder.request_id > cursor)
        async with OmsSessionLocal() as db:
            keys = (await db.scalars(query.order_by(OmsSaleOrder.request_id).limit(100))).all()
        if not keys:
            return
        cursor = keys[-1]
        for key in keys:
            try:
                # 网络等待期间不占用 OMS 连接，也不锁住数据库记录。
                state = await snapshot(http, key)
                async with OmsSessionLocal.begin() as db:
                    sale = await db.get(OmsSaleOrder, key, with_for_update=True)
                    if sale and sale.status == "pending_payment":
                        if (sale.admission_stream_id, sale.tenant_id, sale.campaign_id,
                            sale.warehouse_id) != (state.admission_stream_id, state.tenant_id,
                                                  state.campaign_id, state.warehouse_id):
                            raise ValueError("Unexpected reservation source")
                        sale.status = await order_state(db, state)
            except (httpx.HTTPError, ValueError, SQLAlchemyError) as exc:
                logger.warning("Reconcile failed request=%s error=%s", key, type(exc).__name__)


# 单活动本地演示使用一个定时任务。库存释放和 Redis 回补仍由原有进程负责。
async def reconcile_loop(http: httpx.AsyncClient) -> None:
    while True:
        try:
            await reconcile_once(http)
        except SQLAlchemyError as exc:
            logger.warning("OMS temporarily unavailable: %s", type(exc).__name__)
        await asyncio.sleep(10)
