from uuid import UUID

from sqlalchemy.dialects.mysql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.inventory_stock import (
    InventoryQuotaRestoreOutbox,
    InventoryReservation,
    InventoryStockBalance,
)
from app.schemas.inventory import (
    ReservationSettlementStatus,
    ReserveInventoryRequest,
    ReserveInventoryResponse,
    SettleInventoryRequest,
    SettleInventoryResponse,
)
from datetime import datetime, timedelta
from sqlalchemy import DateTime, func, select

RESERVATION_TTL = timedelta(minutes=15)


# 统一用 MySQL 当前 UTC 时间计算预占期限和判断到期。
async def _inventory_utc_now(db: AsyncSession) -> datetime:
    now = await db.scalar(select(func.utc_timestamp(6, type_=DateTime())))
    if now is None:
        raise RuntimeError("Could not read the MySQL clock")
    return now

# 同一个请求 ID 已绑定了另一组仓库、SKU 或件数。
class ReservationRequestConflict(ValueError):
    pass


# 在一个事务内确定预占结果，保存结果供重试使用。
# 决定能不能把货留出来
async def reserve_inventory(
    db: AsyncSession,
    request: ReserveInventoryRequest,
) -> ReserveInventoryResponse:
    async with db.begin():
        # 获取 SQLAlchemy ORM 模型对应的数据库表对象。
        # 使用 MySQL 的 INSERT ... ON DUPLICATE KEY UPDATE 实现请求认领。
        table = InventoryReservation.__table__

        # 首次收到请求时创建预占记录，并保存完整的原始业务参数。
        # 活动来源需要与预占记录一起持久化，
        # 避免后续库存释放依赖已经过期或被清理的 Redis 消息。
        claim = insert(table).values(

            # 同一个业务请求始终使用相同的 UUID。
            request_id=request.request_id,
            # 保留 Redis 原始消息编号，避免迟到的释放事件回补到重开的活动。
            admission_stream_id=request.admission_stream_id,

            # 保存当前预占所属的租户和活动编号。
            # 普通库存预占时两个字段均为 None。
            tenant_id=request.tenant_id,
            campaign_id=request.campaign_id,

            # 保存需要预占的仓库、商品规格和数量。
            warehouse_id=request.warehouse_id,
            sku=request.sku,
            quantity=request.quantity,

            # pending 表示当前事务尚未完成真实库存判断。
            status="pending",
        )

        # 如果 request_id 已经存在，保留数据库中的原始请求参数和结果。
        # 不能使用重试请求中的活动编号覆盖之前保存的活动来源。
        await db.execute(
            claim.on_duplicate_key_update(
                request_id=table.c.request_id
            )
        )
        """
        INSERT INTO inventory_reservations (...)
        VALUES (...)
        ON DUPLICATE KEY UPDATE request_id = 表.request_id; 重复的键 执行 ...
        """
        # 取回锁定的请求记录。刷新会话中可能已经加载过的旧值。
        reservation = await db.get(
            InventoryReservation, #	告诉 SQLAlchemy 去查预占请求表
            request.request_id,
            with_for_update=True, #读取时加锁
            populate_existing=True,
        )
        if reservation is None:
            raise RuntimeError("预占请求记录未成功认领")

        # 从已经锁定的数据库记录中读取首次请求的完整业务参数。
        # 这些参数共同决定本次库存预占对应的业务范围。
        original_parameters = (
            reservation.admission_stream_id,
            reservation.tenant_id,
            reservation.campaign_id,
            reservation.warehouse_id,
            reservation.sku,
            reservation.quantity,
        )

        # 提取当前收到的请求参数。
        # 正常重试必须与首次成功认领该 request_id 的参数完全一致。
        incoming_parameters = (
            request.admission_stream_id,
            request.tenant_id,
            request.campaign_id,
            request.warehouse_id,
            request.sku,
            request.quantity,
        )

        # 同一个请求 ID 不能跨租户、跨活动或跨商品复用。
        # 参数冲突时抛出异常，交给外层数据库事务回滚，
        # 再由库存 API 将冲突映射为 HTTP 409。
        if original_parameters != incoming_parameters:
            raise ReservationRequestConflict(
                "同一个 request_id 不能用于不同的预占参数或活动来源"
            )

        # 只有首次处理时才查库存。重试直接使用数据库里保存的结果。
        if reservation.status == "pending":
            balance = await db.get(
                InventoryStockBalance,
                {"warehouse_id": request.warehouse_id, "sku": request.sku},
                with_for_update=True,
                populate_existing=True,
            )

            # 沿用库存查询接口的精确标识语义。
            if (
                balance is None
                or balance.warehouse_id != request.warehouse_id
                or balance.sku != request.sku
            ):
                reservation.status = "stock_not_found"
            elif balance.available_quantity < request.quantity:
                reservation.status = "insufficient_stock"
            else:
                # 库存行已锁定。只给真正成功的新预占计算一次期限。
                now = await _inventory_utc_now(db)
                balance.reserved_quantity += request.quantity
                reservation.status = "reserved"
                reservation.expires_at = now + RESERVATION_TTL

            # 仅在首次得到明确拒绝时登记补偿。请求重试直接重放原结果。
            if reservation.status in ("stock_not_found", "insufficient_stock"):
                await _record_quota_restore(db, reservation)

        # 先把事务内的结果转成 API 响应，退出事务块后才返回。
        result = ReserveInventoryResponse.model_validate(
            reservation,
            from_attributes=True,
        )

    return result
    
    
# 指定的请求 ID 从未生成过预占记录。
class ReservationNotFound(ValueError):
    pass


# 预占未成功，或已执行与本次请求相反的结算动作。
class ReservationSettlementConflict(ValueError):
    pass


# 原子地确认或释放一条预占。同一动作重试时重放结果。
# 决定已经留出来的货是扣减还是释放
async def settle_inventory(
    db: AsyncSession,
    request_id: UUID,
    request: SettleInventoryRequest,
) -> SettleInventoryResponse:
    target_status: ReservationSettlementStatus = (
        "confirmed" if request.action == "confirm" else "released"
    )

    async with db.begin():
        # 沿用预占的加锁顺序。先锁请求行，再决定需不需要锁库存。
        reservation = await db.get(
            InventoryReservation,
            request_id,
            with_for_update=True,
            populate_existing=True,
        )
        if reservation is None:
            raise ReservationNotFound("Reservation not found")
        if reservation.status != "reserved":
            raise ReservationSettlementConflict("Reservation did not reserve stock")

        # 终态相同则重放。终态相反则拒绝，防止已经确认后又释放。
        if reservation.settlement_status not in (None, target_status):
            raise ReservationSettlementConflict("Reservation already settled differently")

        if reservation.settlement_status is None:
            await _apply_reservation_settlement(db, reservation, target_status)
        # if reservation.settlement_status is None:
        #     # 仓库、SKU、数量一律使用当初成功预占时保存的数据。
        #     balance = await db.get(
        #         InventoryStockBalance,
        #         {"warehouse_id": reservation.warehouse_id, "sku": reservation.sku},
        #         with_for_update=True,
        #         populate_existing=True,
        #     )
        #     quantity = reservation.quantity
        #     if balance is None or balance.reserved_quantity < quantity:
        #         raise RuntimeError("Reserved inventory balance is inconsistent")
        #     if (balance.warehouse_id, balance.sku) != (
        #         reservation.warehouse_id,
        #         reservation.sku,
        #     ):
        #         raise RuntimeError("Reserved inventory identity is inconsistent")
        #     # 两条记录都已加锁。只有首次确认需要判断预占是否过期。
        #     if target_status == "confirmed" and reservation.expires_at is not None:
        #         now = await _inventory_utc_now(db)
        #         if now >= reservation.expires_at:
        #             raise ReservationSettlementConflict("Reservation has expired")
        #     # release和confirm两种动作都结束这一笔预占。确认还需要扣减实际在库量。
        #     balance.reserved_quantity -= quantity
        #     if target_status == "confirmed":
        #         balance.on_hand_quantity -= quantity
        #
        #     # 余额变化和结算终态随同一事务一起提交。
        #     reservation.settlement_status = target_status

    return SettleInventoryResponse(request_id=request_id, settlement_status=target_status)


# 调用方已经锁住预占行。本函数锁库存行并应用一次结算。
async def _apply_reservation_settlement(
    db: AsyncSession,
    reservation: InventoryReservation,
    target_status: ReservationSettlementStatus,
) -> None:
    # 从原预占记录读取仓库、SKU 和数量，并锁住对应余额。
    balance = await db.get(
        InventoryStockBalance,
        {"warehouse_id": reservation.warehouse_id, "sku": reservation.sku},
        with_for_update=True,
        populate_existing=True,
    )
    quantity = reservation.quantity
    if balance is None or balance.reserved_quantity < quantity:
        raise RuntimeError("Reserved inventory balance is inconsistent")
    if (balance.warehouse_id, balance.sku) != (
        reservation.warehouse_id,
        reservation.sku,
    ):
        raise RuntimeError("Reserved inventory identity is inconsistent")

    # 首次确认要在两把锁都拿到之后，重新判断是否到期。
    if target_status == "confirmed" and reservation.expires_at is not None:
        now = await _inventory_utc_now(db)
        if now >= reservation.expires_at:
            raise ReservationSettlementConflict("Reservation has expired")

    # release和confirm两个动作都减少预占量，只有确认才减少在库量。
    balance.reserved_quantity -= quantity
    if target_status == "confirmed":
        balance.on_hand_quantity -= quantity

    # 由调用方的事务一起提交余额和结算状态。
    reservation.settlement_status = target_status
    # 只有商品被释放时，才需要恢复原来占用的活动名额。
    # 已确认扣减的商品已经售出，不应重新放出活动名额。
    if target_status == "released":
        await _record_quota_restore(
            db,
            reservation,
        )


# 与首次预占失败或释放操作共用事务。由外层一起提交库存变动和回补事件。
async def _record_quota_restore(
    db: AsyncSession, reservation: InventoryReservation
) -> None:
    # 普通预占和历史记录没有准入凭据，不应增加活动名额。
    if reservation.admission_stream_id is None:
        return
    if not reservation.tenant_id or not reservation.campaign_id or reservation.quantity != 1:
        raise ValueError("Invalid Stream reservation source")

    # 首次投递立即可用。事件主键与预占 ID 相同，每笔预占最多登记一次。
    db.add(
        InventoryQuotaRestoreOutbox(
            request_id=reservation.request_id,
            tenant_id=reservation.tenant_id,
            campaign_id=reservation.campaign_id,
            warehouse_id=reservation.warehouse_id,
            sku=reservation.sku,
            quantity=reservation.quantity,
            next_attempt_at=await _inventory_utc_now(db),
        )
    )


# 用一次短查询获取候选 ID，最早到期的优先。
async def find_expired_reservation_ids(
    db: AsyncSession,
    batch_size: int,
) -> list[UUID]:
    async with db.begin():
        query = (
            select(InventoryReservation.request_id)
            .where(
                InventoryReservation.status == "reserved",
                InventoryReservation.settlement_status.is_(None),
                InventoryReservation.expires_at <= func.utc_timestamp(6),
            )
            .order_by(InventoryReservation.expires_at, InventoryReservation.request_id)
            .limit(batch_size)
        )
        request_ids = list(await db.scalars(query)) #返回一组单列值，这里是 request_id

    return request_ids


# 锁住并重新检查单笔候选。只有本次确实释放时才返回 True。
async def release_expired_reservation(db: AsyncSession, request_id: UUID) -> bool:
    async with db.begin():
        query = (
            select(InventoryReservation)
            .where(InventoryReservation.request_id == request_id)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
        reservation = await db.scalar(query) #只取一个值，这里查询的是整个 ORM 对象，拿到的是一条预占记录或 None

        # 初次查询以后，可能已经被释放、确认，或者正在被其他事务处理。
        if (
            reservation is None
            or reservation.status != "reserved"
            or reservation.settlement_status is not None
            or reservation.expires_at is None
        ):
            return False

        # 在预占行锁内用同一数据库时钟复查截止时间。
        if reservation.expires_at > await _inventory_utc_now(db):
            return False #还没有到期

        # 释放超时的预占库存
        await _apply_reservation_settlement(db, reservation, "released")

    return True
