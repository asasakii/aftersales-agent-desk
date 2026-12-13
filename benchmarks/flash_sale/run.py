"""本机隔离活动的购买接口压测。项目根目录执行，禁止传入外部目标。"""
import asyncio, hashlib, json, math, random, secrets, subprocess, sys, time
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4, uuid5, NAMESPACE_URL

import httpx
from sqlalchemy import delete, select

from app.core.inventory_database import InventorySessionLocal as Session, inventory_engine
from app.core.inventory_redis import InventoryRedisSettings, open_inventory_redis
from app.models.inventory_stock import InventoryReservation as Reservation, InventoryStockBalance as Stock
from app.models.inventory_stock import InventoryQuotaRestoreOutbox as Event
from app.scripts.consume_inventory_stream import GROUP_NAME
from app.services.inventory_admission_service import InventoryAdmissionScope, initialize_admission_quota

ROOT = Path(__file__).resolve().parent
IMAGE = "aftersales-agent-desk:local"
PREFIX = "aftersales-agent-desk_"
NET = PREFIX + "inventory-redis-net"
BASE = ["docker","compose","--env-file",".env","--env-file",".env.docker","--profile","inventory-stream"]
# 账号摘要清单超过容器启动参数长度限制，用 stdin 装入原应用的环境变量。
# 保持实际认证、路由、Lua、消费者、日志与缓存逻辑不变。
BOOT = """
import json, os, time, uvicorn
while not os.path.exists("/tmp/ready"): time.sleep(0.05)
os.environ.update(json.load(open("/tmp/input.json")))
os.unlink("/tmp/input.json")
uvicorn.run("app.trade_main:app",host="0.0.0.0",port=8000)
"""


# 输出分位数使用 nearest-rank，毫秒保留两位。
def pct(xs,p):
    xs=sorted(xs)
    return round(xs[math.ceil(len(xs)*p)-1],2) if xs else None


# 仅用于本机 Docker 操作，等待命令返回并检查退出码。
def command(args, data=None):
    return subprocess.run(args,input=data,text=True,capture_output=True,check=True).stdout.strip()


# 每轮独立活动、仓库和消息组，结束后只清理由本次调用创建的数据。
async def bench(rate,total,stock,limit,mode="inventory"):
    assert 0<rate<=10000 and total%10==0 and 10<=total<=30000 and 0<stock<=1000 and 1<=limit<=1024
    hosts={"localhost","127.0.0.1","::1"}
    if inventory_engine.url.host not in hosts or inventory_engine.url.database!="inventory" or urlsplit(InventoryRedisSettings().inventory_redis_url.get_secret_value()).hostname not in hosts:
        raise RuntimeError("Local inventory only")
    tag=uuid4().hex[:16]
    scope=InventoryAdmissionScope("BENCH","C-"+tag,"LOAD-"+tag,"ACCESSORY-BLACK")
    with_orders = mode in ("orders","smoke")
    if with_orders:
        from benchmarks.flash_sale import orders
        orders.guard(scope)
    key,stream=scope.redis_key(),scope.stream_key()
    w=scope.warehouse_id
    worker,trade="load-worker-"+tag,"load-trade-"+tag
    names=[]
    tokens=[secrets.token_urlsafe(32) for _ in range(total*9//10)]
    order=list(range(len(tokens)))
    # 认证实现按字典遍历。打散用户到达顺序与令牌位置，防止前几个账号偏快。
    random.Random(42).shuffle(order)
    users={str(i):hashlib.sha256(tokens[i].encode()).hexdigest() for i in order}
    async with open_inventory_redis() as redis:
        assert not await redis.exists(key,stream)
        now=(await redis.time())[0]
        cfg=dict(SALE_TENANT=scope.tenant_id,SALE_CAMPAIGN=scope.campaign_id,SALE_WAREHOUSE=w,
                 SALE_SKU=scope.sku,SALE_ENABLED="true",SALE_STARTS=str(now),SALE_ENDS=str(now+600),
                 SALE_USERS=json.dumps(users),INVENTORY_REDIS_URL="redis://inventory-redis:6379/0")
        async with Session.begin() as db:
            db.add(Stock(warehouse_id=w,sku=scope.sku,on_hand_quantity=stock,reserved_quantity=0))
        try:
            assert await initialize_admission_quota(redis,scope,quota=stock,ends_at_epoch=now+600)=="initialized"
            # 交易消费者通过 Compose 获取 OMS 连接和建单开关，只覆盖临时活动参数。
            base=BASE
            service="inventory-stream-worker"
            if with_orders:
                base=BASE+["--env-file",".env.flash-sale","-f","compose.yaml","-f","compose.trade.yaml"]
                service="sale-worker"
            command(base+["run","--rm","-d","--no-deps","--name",worker,service,
                    "python","-m","app.scripts.consume_inventory_stream","--tenant-id",scope.tenant_id,
                    "--campaign-id",scope.campaign_id,"--warehouse-id",w,"--sku",scope.sku])
            names.append(worker)
            # 启动单独的交易服务。通过临时文件注入合成摘要，不接触原活动的令牌。
            command(["docker","run","-d","--rm","--name",trade,"--network",NET,
                     "-p","127.0.0.1::8000",IMAGE,"python","-c",BOOT])
            names.append(trade)
            command(["docker","exec","-i",trade,"sh","-c","cat >/tmp/input.json && touch /tmp/ready"],json.dumps(cfg))
            port=int(command(["docker","port",trade,"8000"]).split(":")[-1])
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}",trust_env=False) as h:
                for _ in range(120):
                    try:
                        if (await h.get("/health")).status_code==200 and await redis.xinfo_groups(stream):break
                    except Exception:pass
                    await asyncio.sleep(.1)
                else:raise RuntimeError("Trade/worker not ready")
                # 预热身份解析和 HTTP 路由，错误商品不会消耗额度。
                for token in tokens[:20]:
                    response=await h.post(f"/api/v1/flash-sales/{scope.campaign_id}/purchases",
                        headers={"Authorization":"Bearer "+token,"Idempotency-Key":str(uuid4())},json={"sku":"warmup"})
                    assert response.status_code==404
            # 独立发压进程，采集每次请求的计划、实际发送和响应时间。
            params=dict(tokens=tokens,port=port,campaign=scope.campaign_id,sku=scope.sku,rate=rate,total=total,limit=limit)
            proc=await asyncio.create_subprocess_exec("node",str(ROOT/"load.cjs"),stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE)
            job=asyncio.create_task(proc.communicate(json.dumps(params).encode()))
            curve=[]
            # 每 100ms 采样尚未 ACK 的消息，包含未投递与消费者手中的消息。
            while True:
                g=(await redis.xinfo_groups(stream))[0]
                curve.append([time.time()*1000,g["entries-read"] or 0,g["lag"],g["pending"]])
                if job.done() and not g["lag"] and not g["pending"]:break
                if len(curve)>1800:raise RuntimeError("drain timeout")
                await asyncio.sleep(.01 if with_orders else .1)
            data=json.loads((await job)[0])
            rows=data["samples"]
            window=total*1000/rate
            end=max(window,max(x[5] for x in rows))
            expected={(202,'queued'),(409,'quota_exhausted')}
            errors=sum((x[6],x[7]) not in expected for x in rows)
            queued=[x for x in rows if x[6]==202 and x[7]=='queued']
            hits={x[8] for x in queued}
            # 逐条验证业务请求、消息 ID、账号归属与数据库实际记录。
            events=await redis.xrange(stream)
            ids={m["request_id"]:mid for mid,m in events}
            owners={m["request_id"]:m["buyer_id"] for mid,m in events}
            async with Session() as db:
                records=(await db.scalars(select(Reservation).where(Reservation.warehouse_id==w))).all()
                balance=await db.get(Stock,(w,scope.sku))
                quantities=[balance.on_hand_quantity,balance.reserved_quantity,balance.available_quantity]
                outbox=(await db.scalars(select(Event).where(Event.warehouse_id==w))).all()
            saved={x.request_id.hex:x.admission_stream_id for x in records}
            remaining=int(await redis.hget(key,"remaining"))
            assert saved==ids and len(saved)==len(events)==len(set(owners.values()))<=stock
            assert all(x.status=="reserved" and x.quantity==1 and x.settlement_status is None and x.campaign_id==scope.campaign_id and x.sku==scope.sku for x in records)
            assert quantities==[stock,len(saved),stock-len(saved)] and remaining==stock-len(saved) and not outbox
            assert all(uuid5(NAMESPACE_URL,f"{key}:{x[2].replace('-','')}").hex==x[8].replace('-','') and owners[x[8].replace('-','')]==str(x[1]) for x in queued)
            if not errors:assert len(hits)==len(saved)
            offsets=[t-data["startEpoch"] for t,n,lag,p in curve if n==len(saved) and lag==0 and p==0]
            result=dict(tag=tag,rate=rate,planned=total,accounts=len(tokens),stock=stock,window_ms=window,limit=limit,
                started=len(rows),unique_sent=len({x[1] for x in rows}),skipped=data['skipped'],peak=data['peak'],
                by_status=dict(Counter(f"{x[6]} {x[7]}" for x in rows)),errors=errors,
                completed_in_window=sum(x[5]<=window for x in rows),throughput=round(len(rows)*1000/end,2),
                sent_in_window=sum(x[3]<=window for x in rows),elapsed_ms=round(end,2),
                p95_ms=pct([x[5]-x[3] for x in rows],.95),p99_ms=pct([x[5]-x[3] for x in rows],.99),
                queued_p95_ms=pct([x[5]-x[3] for x in queued],.95),
                launch_p99_ms=pct([x[3]-x[4] for x in rows],.99),queue_peak=max((lag or 0)+p for t,n,lag,p in curve),
                ack_observed_ms=round(min(offsets),1) if offsets else None,queued_unique=len(hits),stream=len(events),
                mysql_reserved=len(saved),balance=quantities,redis_remaining=remaining,pending=curve[-1][-1],lag=curve[-1][-2],reconciled=True)
            dest=ROOT/"results"
            audit=[]
            if with_orders:
                assert len(saved)==stock and errors==0 and len(hits)==stock
                audit=await orders.verify(scope,records,owners)
                result.update(orders=len(audit),oms_items_verified=len(audit),mode=mode)
                if mode=="smoke":
                    result["followup"]=await orders.smoke(scope,redis,records,owners,
                        f"http://127.0.0.1:{port}",tokens,rows)
                dest=ROOT/"order_results"
            dest.mkdir(exist_ok=True)
            (dest/(tag+".json")).write_text(json.dumps(result,indent=2))
            print(json.dumps(result),flush=True)
            import gzip
            with gzip.open(dest/(tag+".json.gz"),'wt') as f:json.dump(dict(samples=rows,curve=curve,start=data['startEpoch'],admissions=ids,orders=audit),f)
        finally:
            if names:command(["docker","stop","-t","3",*names])
            if with_orders:await orders.cleanup(scope)
            await redis.delete(key,stream)
            async with Session.begin() as db:
                for model in (Event,Reservation,Stock):
                    await db.execute(delete(model).where(model.warehouse_id==w))


# 重复运行时不复用任何活动数据。
async def main():
    try:
        args=sys.argv[1:]
        mode=args.pop(0)[2:] if args and args[0] in ("--orders","--smoke") else "inventory"
        for spec in args:
            await bench(*map(int,spec.split(',')),mode=mode)
    finally:
        await inventory_engine.dispose()
        if mode!="inventory":
            from app.core.oms_database import oms_engine
            await oms_engine.dispose()


if __name__=="__main__":
    asyncio.run(main())
