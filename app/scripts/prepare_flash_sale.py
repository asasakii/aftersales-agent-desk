import asyncio
import json
import os
import secrets
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4
from dotenv import dotenv_values

from app.core.inventory_database import InventorySessionLocal, inventory_engine
from app.core.inventory_redis import InventoryRedisSettings, open_inventory_redis
from app.models.inventory_stock import InventoryStockBalance
from app.services.inventory_admission_service import InventoryAdmissionScope, initialize_admission_quota

ROOT = Path(__file__).resolve().parents[2]


# 只为本机教学环境创建独立的一件库存、一个名额与两个随机测试账号。
async def prepare() -> None:
    db = inventory_engine.url
    redis_url = InventoryRedisSettings().inventory_redis_url.get_secret_value()
    local = {"localhost", "127.0.0.1", "::1"}
    if db.host not in local or db.database != "inventory" or urlsplit(redis_url).hostname not in local:
        raise ValueError("Local inventory MySQL and Redis required")
    config = ROOT / ".env"
    # 避免重复初始化覆盖原活动或生成不匹配的凭据。
    if any(key.startswith("SALE_") for key in dotenv_values(config)):
        raise FileExistsError("Archive existing SALE_ settings before preparing another campaign.")

    # 每场活动使用新的编号和仓库，不复用现有示例商品的库存余额。
    run = uuid4().hex
    scope = InventoryAdmissionScope("LAB", "SALE-" + run, "LAB-" + run, "ACCESSORY-BLACK")
    tokens = {name: secrets.token_urlsafe(32) for name in ("alice", "bob")}
    digests = {name: sha256(token.encode()).hexdigest() for name, token in tokens.items()}
    async with open_inventory_redis() as redis:
        # 统一以 Redis 时间为准。本地演练持续一小时，服务重启不会重置额度。
        starts = int((await redis.time())[0])
        ends = starts + 3600
        async with InventorySessionLocal.begin() as session:
            session.add(InventoryStockBalance(
                warehouse_id=scope.warehouse_id, sku=scope.sku,
                on_hand_quantity=1, reserved_quantity=0,
            ))
        outcome = await initialize_admission_quota(redis, scope, quota=1, ends_at_epoch=ends)
        if outcome != "initialized":
            raise RuntimeError(f"Could not initialize {scope.campaign_id}")

    # 按行追加，避免重新序列化用户原来的注释。
    with config.open("a", encoding="utf-8", opener=lambda name, flags: os.open(name, flags, 0o600)) as out:
        config.chmod(0o600)
        out.write("\n# 秒杀演练，明文令牌仅限本机\n")
        out.write(f"SALE_DEMO_TOKENS='{json.dumps(tokens)}'\n")
        out.write( "\n".join([
            f"SALE_TENANT={scope.tenant_id}", f"SALE_CAMPAIGN={scope.campaign_id}",
            f"SALE_WAREHOUSE={scope.warehouse_id}", f"SALE_SKU={scope.sku}",
            f"SALE_STARTS={starts}", f"SALE_ENDS={ends}", "SALE_ENABLED=true",
            f"SALE_USERS='{json.dumps(digests)}'", "",
        ]))
    print("Prepared", scope.campaign_id, scope.warehouse_id)


# 无论准备是否成功，都释放脚本自己的数据库连接池。
async def main() -> None:
    try:
        await prepare()
    finally:
        await inventory_engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
