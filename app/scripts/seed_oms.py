import asyncio

from sqlalchemy import select
from sqlalchemy.dialects.mysql import insert
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings
from app.models.oms_order import OmsOrder, OmsOrderItem


ORDER_NO = "ORDER900001"
USER_ID = "USER-FULFILLMENT-TEST"
LINE_ID = "LINE-1"
SKU = "ACCESSORY-BLACK"
QUANTITY = 1


# 将一笔合成订单导入本机 OMS 开发库，供后续商品明细接口联调。
async def seed_oms() -> None:
    # 从根目录 .env 读取 OMS 专用连接，并确认目标是本机的 oms 库。
    configured_url = settings.oms_database_url
    if configured_url is None:
        raise RuntimeError("请先在 .env 中配置 OMS_DATABASE_URL")

    database_url = make_url(configured_url.get_secret_value())
    if database_url.host not in {"127.0.0.1", "localhost", "::1"} or database_url.database != "oms":
        raise RuntimeError("这个合成数据脚本只允许写入本机 MySQL 的 oms 库")

    # 用上轮定义的两个模型取得底层表，构造 MySQL 插入语句。
    order_table = OmsOrder.__table__
    item_table = OmsOrderItem.__table__
    engine = create_async_engine(database_url)

    try:
        # 订单头和商品行共用一个事务。中途抛出异常时一起回滚。
        async with engine.begin() as connection:
            # 首次运行时插入订单头。已有订单时保留原来的字段值。
            insert_order = insert(order_table).values(
                order_no=ORDER_NO,
                user_id=USER_ID,
            )
            await connection.execute(
                insert_order.on_duplicate_key_update(id=order_table.c.id)
            )

            # 首次插入和重复运行都按订单号回查 id，供商品行外键使用。
            order_result = await connection.execute(
                select(OmsOrder.id, OmsOrder.user_id).where(
                    OmsOrder.order_no == ORDER_NO
                )
            )
            order = order_result.one()
            if order.user_id != USER_ID:
                raise ValueError(f"订单 {ORDER_NO} 已存在，所属用户与合成样例不一致")

            # 用刚查到的订单主键关联商品行。重复行号时保留已有内容。
            insert_item = insert(item_table).values(
                order_id=order.id,
                line_id=LINE_ID,
                sku=SKU,
                quantity=QUANTITY,
            )
            await connection.execute(
                insert_item.on_duplicate_key_update(id=item_table.c.id)
            )

            # 确认库里的商品行符合联调样例，避免把冲突数据当成导入成功。
            item_result = await connection.execute(
                select(OmsOrderItem.sku, OmsOrderItem.quantity).where(
                    OmsOrderItem.order_id == order.id,
                    OmsOrderItem.line_id == LINE_ID,
                )
            )
            item = item_result.one()
            if (item.sku, item.quantity) != (SKU, QUANTITY):
                raise ValueError(f"订单 {ORDER_NO} 的商品行 {LINE_ID} 与合成样例不一致")
    finally:
        # 脚本完成或失败时，都释放数据库连接资源。
        await engine.dispose()

    # 只有事务成功提交后，才打印导入结果。
    print(f"OMS seed ready: {ORDER_NO} / {LINE_ID} / {SKU} x {QUANTITY}")


if __name__ == "__main__":
    asyncio.run(seed_oms())