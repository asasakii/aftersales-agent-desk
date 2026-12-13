import argparse
import asyncio
from collections import Counter
from math import ceil
from time import perf_counter
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from sqlalchemy import func, select

from app.core.inventory_database import InventorySessionLocal, inventory_engine
from app.models.inventory_stock import InventoryReservation, InventoryStockBalance
from app.schemas.inventory import ReserveInventoryRequest
from app.services.inventory_client import InventoryClient


INITIAL_STOCK = 100
TOTAL_REQUESTS = 1_000
ARRIVAL_SECONDS = 10.0
SKU = "ACCESSORY-BLACK"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


# 每次运行创建一个独立仓库，压测不会占用示例订单使用的库存。
async def seed_stock(warehouse_id: str) -> None:
    async with InventorySessionLocal.begin() as db:
        db.add(
            InventoryStockBalance(
                warehouse_id=warehouse_id,
                sku=SKU,
                on_hand_quantity=INITIAL_STOCK,
                reserved_quantity=0,
            )
        )


# 按固定时间表提交请求，记录从实际发起调用到收到结果的耗时。
async def run_arrivals(
    client: InventoryClient, warehouse_id: str
) -> list[tuple[str, float, float]]:
    # 捕获单个请求的异常，让其他并发请求仍能完成。
    async def send_one(
        request: ReserveInventoryRequest, scheduled_at: float
    ) -> tuple[str, float, float]:
        launched_at = perf_counter()
        try:
            outcome = (await client.reserve(request)).status
        except (httpx.HTTPError, ValueError) as exc:
            outcome = f"error:{type(exc).__name__}"
        return outcome, perf_counter() - launched_at, launched_at - scheduled_at

    requests = [
        ReserveInventoryRequest(
            request_id=uuid4(), warehouse_id=warehouse_id, sku=SKU, quantity=1
        )
        for _ in range(TOTAL_REQUESTS)
    ]
    tasks = []
    started_at = perf_counter()
    interval = ARRIVAL_SECONDS / TOTAL_REQUESTS
    for index, request in enumerate(requests):
        scheduled_at = started_at + index * interval
        await asyncio.sleep(max(0.0, scheduled_at - perf_counter()))
        tasks.append(asyncio.create_task(send_one(request, scheduled_at)))

    return await asyncio.gather(*tasks)


# 从 MySQL 独立读回余额和记录数，核对 HTTP 返回结果。
async def read_snapshot(warehouse_id: str) -> tuple[tuple[int, int, int], dict[str, int]]:
    async with InventorySessionLocal() as db:
        balance = await db.get(
            InventoryStockBalance, {"warehouse_id": warehouse_id, "sku": SKU}
        )
        if balance is None:
            raise RuntimeError("Benchmark stock record not found")

        rows = await db.execute(
            select(InventoryReservation.status, func.count())
            .where(
                InventoryReservation.warehouse_id == warehouse_id,
                InventoryReservation.sku == SKU,
            )
            .group_by(InventoryReservation.status)
        )
        quantities = (
            balance.on_hand_quantity,
            balance.reserved_quantity,
            balance.available_quantity,
        )
        return quantities, dict(rows.all())


# 运行本机开发基线，输出客户端指标和独立的库存核对结果。
async def main(api_url: str) -> None:
    db_url = inventory_engine.url
    if (
        urlsplit(api_url).hostname not in LOCAL_HOSTS
        or db_url.host not in LOCAL_HOSTS
        or db_url.database != "inventory"
    ):
        raise ValueError("This benchmark requires the local inventory API and database")

    warehouse_id = f"BENCH-{uuid4().hex}"
    try:
        async with httpx.AsyncClient(
            base_url=api_url, timeout=5.0, trust_env=False
        ) as http:
            health_url = http.base_url.copy_with(path="/health/db", query=None)
            health = await http.get(health_url)
            health.raise_for_status()
            await seed_stock(warehouse_id)
            print(f"warehouse={warehouse_id} planned={TOTAL_REQUESTS}")
            samples = await run_arrivals(InventoryClient(http), warehouse_id)

        outcomes = Counter(outcome for outcome, _, _ in samples)
        successful = sorted(
            elapsed for outcome, elapsed, _ in samples if outcome == "reserved"
        )
        p95 = (
            f"{successful[ceil(len(successful) * 0.95) - 1] * 1000:.2f}"
            if successful
            else "n/a"
        )
        latest_launch = max(delay for _, _, delay in samples) * 1000
        quantities, database_outcomes = await read_snapshot(warehouse_id)

        print(f"attempted={len(samples)} outcomes={dict(outcomes)}")
        print(f"reserved_p95_ms={p95} max_launch_delay_ms={latest_launch:.2f}")
        print(f"mysql_balance={quantities} mysql_outcomes={database_outcomes}")

        expected = {
            "reserved": INITIAL_STOCK,
            "insufficient_stock": TOTAL_REQUESTS - INITIAL_STOCK,
        }
        expected_balance = (INITIAL_STOCK, INITIAL_STOCK, 0)
        if (
            outcomes != expected
            or database_outcomes != expected
            or quantities != expected_balance
        ):
            raise RuntimeError(f"Inventory baseline did not reconcile for {warehouse_id}")

        print("PASS: inventory direct baseline reconciled")
    finally:
        await inventory_engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Direct inventory reservation load benchmark")
    parser.add_argument("--base-url", default="http://127.0.0.1:18083/inventory/")
    args = parser.parse_args()
    asyncio.run(main(args.base_url))