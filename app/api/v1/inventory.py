from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.inventory_database import get_inventory_db
from app.models.inventory_stock import InventoryStockBalance
from app.schemas.inventory import InventoryStock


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