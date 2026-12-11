from fastapi import FastAPI, HTTPException

from app.schemas.inventory import InventoryStock
from app.schemas.oms import OmsOrderItems, OmsOrderLine


# 创建独立的模拟应用，提供 OMS 和库存两组 HTTP 接口。
app = FastAPI(title="Mock OMS and Inventory API")

# 按合成订单号保存商品行，供模拟 OMS 返回原购买数量和 SKU。
ORDER_ITEMS_BY_NUMBER = {
    "ORDER900001": [
        OmsOrderLine(line_id="LINE-1", sku="ACCESSORY-BLACK", quantity=1),
    ],
}

# 用 SKU 和仓库编号组成查询键，同一款商品在各仓库分别维护可用量。
AVAILABLE_BY_SKU_AND_WAREHOUSE = {
    ("ACCESSORY-BLACK", "WH-DE-01"): 3,
    ("ACCESSORY-BLACK", "WH-DE-02"): 0,
}


# 模拟 OMS 的订单明细接口，根据路径中的订单号返回商品行。
@app.get("/oms/orders/{order_no}/items")
async def get_order_items(order_no: str) -> OmsOrderItems:
    # 从订单数据中查找对应的商品行。
    items = ORDER_ITEMS_BY_NUMBER.get(order_no)

    # 订单号没有对应记录时，按模拟接口契约返回 404。
    if items is None:
        raise HTTPException(status_code=404, detail="Order not found")

    # 按已定义的 OMS 响应模型返回订单号和商品明细。
    return OmsOrderItems(order_no=order_no, items=items)


# 模拟库存查询接口，根据查询参数返回指定仓库的 SKU 可用量。
@app.get("/inventory/stock")
async def get_stock(sku: str, warehouse_id: str) -> InventoryStock:
    # 用 SKU 和仓库一起查找，避免把其他仓库的数量混进来。
    available = AVAILABLE_BY_SKU_AND_WAREHOUSE.get((sku, warehouse_id))

    # 查不到记录时返回 404。可用量为 0 的记录仍然正常返回。
    if available is None:
        raise HTTPException(status_code=404, detail="Inventory record not found")

    # 返回查询标识和可用量，给库存客户端核对这条记录的归属。
    return InventoryStock(
        sku=sku,
        warehouse_id=warehouse_id,
        available_quantity=available,
    )