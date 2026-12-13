from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.ext.asyncio import AsyncSession
from uuid import UUID
from app.core.inventory_database import get_inventory_db
from app.schemas.inventory import (
    InventoryStock,
    ReserveInventoryRequest,
    ReserveInventoryResponse,
    SettleInventoryRequest,
    SettleInventoryResponse,
    ReservationSnapshot,
)
from app.services.inventory_reservation_service import (
    ReservationRequestConflict,
    reserve_inventory,
    ReservationNotFound,
    ReservationSettlementConflict,
    settle_inventory,
)
from app.models.inventory_stock import (
    InventoryStockBalance,
    InventoryReservation,
)
router = APIRouter(prefix="/inventory", tags=["inventory"])


# 按仓库和 SKU 查余额，返回库存客户端已支持的可用量格式。
@router.get("/stock", response_model=InventoryStock)
async def get_stock(
    sku: str,
    warehouse_id: str,
    db: AsyncSession = Depends(get_inventory_db),
) -> InventoryStock:
    # 两个字段共同定位一条余额记录，用字典按主键列名传值。
    balance = await db.get(
        InventoryStockBalance,
        {"warehouse_id": warehouse_id, "sku": sku},
    )

    # 延续模拟接口的精确标识匹配。找到的零余额记录会继续返回。
    if balance is None or balance.warehouse_id != warehouse_id or balance.sku != sku:
        raise HTTPException(status_code=404, detail="Inventory record not found")

    # 复用模型的计算属性，得到在库数量减去已预占数量。
    return InventoryStock(
        sku=balance.sku,
        warehouse_id=balance.warehouse_id,
        available_quantity=balance.available_quantity,
    )
    
    
# 在独立库存服务中接收本机开发环境的库存预占请求。
@router.post("/reservations", response_model=ReserveInventoryResponse)
async def create_reservation(
    request: ReserveInventoryRequest,
    response: Response,
    db: AsyncSession = Depends(get_inventory_db),
) -> ReserveInventoryResponse:
    try:
        # 函数返回时事务已经提交。库存不足等结果也已保存，供重试重放。
        result = await reserve_inventory(db, request)
    except ReservationRequestConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    # 根据业务结果设置 HTTP 状态，同时保留统一的响应字段。
    if result.status == "insufficient_stock":
        response.status_code = 409
    elif result.status == "stock_not_found":
        response.status_code = 404

    return result
    
    
# 接收库存结算指令，并把业务异常映射成 HTTP 状态。
@router.post("/reservations/{request_id}/settlement", response_model=SettleInventoryResponse)
async def settle_reservation(
    request_id: UUID,
    request: SettleInventoryRequest,
    db: AsyncSession = Depends(get_inventory_db),
) -> SettleInventoryResponse:
    try:
        return await settle_inventory(db, request_id, request)
    except ReservationNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ReservationSettlementConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

# 根据购买请求编号查询当前库存预占状态。
# 该接口只读取已有记录，不进行二次预占。
@router.get(
    "/reservations/{request_id}",
    response_model=ReservationSnapshot,
)
async def reservation_snapshot(
    request_id: UUID,
    db: AsyncSession = Depends(get_inventory_db),
) -> ReservationSnapshot:

    # 使用预占表主键直接查询对应记录。
    row = await db.get(
        InventoryReservation,
        request_id,
    )

    # 查不到记录时不能推断为已经释放。
    # 消费者需要保留消息并等待后续重试。
    if row is None:
        raise HTTPException(
            404,
            "Reservation not found",
        )

    # 尚未确定最终结果的预占暂时不允许建单。
    if row.status == "pending":
        raise HTTPException(
            503,
            "Reservation pending",
        )

    # 从 ORM 对象读取字段，转换成经过校验的响应模型。
    return ReservationSnapshot.model_validate(
        row,
        from_attributes=True,
    )