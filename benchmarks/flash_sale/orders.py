"""本机一次性秒杀活动的订单对账与超时演练。"""
import asyncio
import time
from uuid import UUID

import httpx
from sqlalchemy import delete, func, select

from app.core.inventory_database import InventorySessionLocal
from app.core.oms_database import OmsSessionLocal, oms_engine
from app.models.inventory_stock import InventoryReservation, InventoryQuotaRestoreOutbox
from app.models.oms_order import OmsOrder, OmsOrderItem, OmsSaleOrder
from app.scripts.consume_inventory_stream import GROUP_NAME


# 只为本机新建的 BENCH 活动开启写入和清理。
def guard(scope):
    if (oms_engine.url.host not in {"localhost","127.0.0.1","::1"}
            or scope.tenant_id != "BENCH" or not scope.warehouse_id.startswith("LOAD-")):
        raise RuntimeError("Expected local benchmark")


# 逐笔核对 Stream、库存与 OMS 三张表，额外通过 OMS HTTP 接口读取商品行。
async def verify(scope, records, owners):
    guard(scope)
    saved = {row.request_id:row for row in records}
    async with OmsSessionLocal() as db:
        sales = (await db.scalars(select(OmsSaleOrder).where(
            OmsSaleOrder.warehouse_id == scope.warehouse_id))).all()
        assert {s.request_id for s in sales} == set(saved)
        orders = (await db.scalars(select(OmsOrder).where(
            OmsOrder.order_no.in_(["FS"+k.hex for k in saved])))).all()
        lines = (await db.scalars(select(OmsOrderItem).where(
            OmsOrderItem.order_id.in_([o.id for o in orders])))).all()
    assert len(sales)==len(orders)==len(lines)==len(owners)
    heads = {o.id:o for o in orders}
    items = {i.order_id:i for i in lines}
    audit = []
    async with httpx.AsyncClient(base_url="http://127.0.0.1:18082", trust_env=False) as http:
        for sale in sales:
            k = sale.request_id
            r, o, line = saved[k], heads[sale.order_id], items[sale.order_id]
            assert (sale.status,sale.expires_at,sale.admission_stream_id)==(
                "pending_payment",r.expires_at,r.admission_stream_id)
            assert sale.campaign_id==scope.campaign_id and sale.tenant_id==scope.tenant_id
            assert o.user_id==owners[k.hex] and o.order_no=="FS"+k.hex
            assert (line.line_id,line.sku,line.quantity)==("1",scope.sku,1)
            resp = await http.get(f"/oms/orders/{o.order_no}/items")
            assert resp.status_code==200 and resp.json()==dict(order_no=o.order_no,
                items=[dict(line_id="1",sku=scope.sku,quantity=1)])
            audit.append([k.hex,o.order_no,o.user_id,sale.admission_stream_id,line.sku,line.quantity,sale.status])
    return audit


# 仅对一件合成商品重放 Stream 并加速到期，观察真实扫描器和回补进程。
async def smoke(scope,redis,records,owners,http_base,tokens,rows):
    guard(scope)
    assert len(records)==1
    key=records[0].request_id
    stream=scope.stream_key()
    # 回拨独立活动消费组游标，原始消息编号和请求号不变。
    await redis.xgroup_setid(stream,GROUP_NAME,"0-0")
    for _ in range(150):
        await asyncio.sleep(.1)
        g=(await redis.xinfo_groups(stream))[0]
        if g["last-delivered-id"]==records[0].admission_stream_id and not g["pending"]:
            break
    else:raise RuntimeError("Replay not acknowledged")
    await verify(scope,records,owners)
    async with InventorySessionLocal.begin() as db:
        r=await db.get(InventoryReservation,key,with_for_update=True)
        assert r.warehouse_id==scope.warehouse_id and r.settlement_status is None
        r.expires_at=func.utc_timestamp(6)
    for _ in range(180):
        await asyncio.sleep(.25)
        async with InventorySessionLocal() as db:
            r=await db.get(InventoryReservation,key)
            event=await db.get(InventoryQuotaRestoreOutbox,key)
        async with OmsSessionLocal() as db:
            sale=await db.get(OmsSaleOrder,key)
        if (r.settlement_status=="released" and event and event.status=="processed"
                and sale.status=="cancelled" and int(await redis.hget(scope.redis_key(),"remaining"))==1):
            break
    else:raise RuntimeError("Release/restore/cancel timeout")
    # 原来落选的买家复用自己的键再次尝试，必须可以得到新订单。
    lost=next(x for x in rows if x[7]=="quota_exhausted")
    async with httpx.AsyncClient(base_url=http_base,trust_env=False) as http:
        resp=await http.post(f"/api/v1/flash-sales/{scope.campaign_id}/purchases",
            headers={"Authorization":"Bearer "+tokens[lost[1]],"Idempotency-Key":lost[2]},
            json={"sku":scope.sku})
        assert resp.status_code==202
        second=UUID(resp.json()["request_id"])
    for _ in range(150):
        await asyncio.sleep(.1)
        g=(await redis.xinfo_groups(stream))[0]
        if not g["lag"] and not g["pending"] and await redis.xlen(stream)==2:
            break
    else:raise RuntimeError("Reentry timeout")
    async with OmsSessionLocal() as db:
        assert (await db.get(OmsSaleOrder,second)).status=="pending_payment"
        assert (await db.get(OmsSaleOrder,key)).status=="cancelled"
    async with InventorySessionLocal() as db:
        r=await db.get(InventoryReservation,second)
        assert r.status=="reserved" and r.settlement_status is None
    assert int(await redis.hget(scope.redis_key(),"remaining"))==0
    return dict(replay=True,release=True,restore=True,cancel=True,reentry=True)


# 只移除本次随机仓库的合成订单，按外键依赖顺序清理。
async def cleanup(scope):
    guard(scope)
    async with OmsSessionLocal.begin() as db:
        ids=list(await db.scalars(select(OmsSaleOrder.order_id).where(
            OmsSaleOrder.warehouse_id==scope.warehouse_id,
            OmsSaleOrder.campaign_id==scope.campaign_id,
            OmsSaleOrder.tenant_id=="BENCH")))
        if ids:
            await db.execute(delete(OmsSaleOrder).where(OmsSaleOrder.order_id.in_(ids)))
            await db.execute(delete(OmsOrderItem).where(OmsOrderItem.order_id.in_(ids)))
            await db.execute(delete(OmsOrder).where(OmsOrder.id.in_(ids)))
