import asyncio

from sqlalchemy import select
from sqlalchemy.dialects.mysql import insert
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import settings
from app.models.inventory_stock import InventoryStockBalance


SKU = "ACCESSORY-BLACK"
INITIAL_ON_HAND = {
    "WH-DE-01": 3,
    "WH-DE-02": 0,
}


# 为本机开发库导入有货和零库存两个样例，保留已存在的余额。
async def seed_inventory() -> None:
    # 读取原 .env 中的库存地址，确认写入的是本机 inventory 库。
    configured_url = settings.inventory_database_url
    if configured_url is None:
        raise RuntimeError("请先在 .env 中配置 INVENTORY_DATABASE_URL")

    database_url = make_url(configured_url.get_secret_value())
    if (
        database_url.host not in {"127.0.0.1", "localhost", "::1"}
        or database_url.database != "inventory"
    ):
        raise RuntimeError("这个合成数据脚本只允许写入本机 MySQL 的 inventory 库")

    # 把两个仓库的初始数量整理成一批可插入的行。
    rows = [
        {
            "warehouse_id": warehouse_id,
            "sku": SKU,
            "on_hand_quantity": on_hand_quantity,
            "reserved_quantity": 0,
        }
        for warehouse_id, on_hand_quantity in INITIAL_ON_HAND.items()
    ]

    stock_table = InventoryStockBalance.__table__
    engine = create_async_engine(database_url)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    try:
        # 两个仓库一起提交。代码块中途抛出异常时，本轮写入一起回滚。
        async with session_factory.begin() as session:
            # 已存在的仓库和 SKU 触发联合主键冲突。
            # 只将已有的 SKU 赋回原值，保留在库量和预占量。
            insert_stock = insert(stock_table).values(rows)
            await session.execute(
                insert_stock.on_duplicate_key_update(sku=stock_table.c.sku)
            )

            # 查回库里真实的余额，避免用初始值冒充当前库存。
            statement = (
                select(InventoryStockBalance)
                .where(
                    InventoryStockBalance.sku == SKU,
                    InventoryStockBalance.warehouse_id.in_(list(INITIAL_ON_HAND)),
                )
                .order_by(InventoryStockBalance.warehouse_id)
            )
            result = await session.scalars(statement)
            balances = result.all()
    finally:
        # 不论导入成功还是失败，都释放引擎资源。
        await engine.dispose()

    # 事务已经提交。用模型属性计算可用量，再输出实际存储结果。
    for balance in balances:
        print(
            f"Inventory seed ready: {balance.warehouse_id} / {balance.sku} "
            f"on_hand={balance.on_hand_quantity} "
            f"reserved={balance.reserved_quantity} "
            f"available={balance.available_quantity}"
        )


if __name__ == "__main__":
    asyncio.run(seed_inventory())