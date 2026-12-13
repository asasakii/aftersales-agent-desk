import asyncio
import logging

from app.core.inventory_database import InventorySessionLocal, inventory_engine
from app.services.inventory_reservation_service import (
    find_expired_reservation_ids,
    release_expired_reservation,
)

logger = logging.getLogger(__name__)
BATCH_SIZE = 50
POLL_INTERVAL_SECONDS = 1.0


# 周期扫描到期预占。每次释放使用服务函数自己的单笔事务。
async def run_expiry_worker() -> None:
    try:
        while True:
            released_count = 0
            async with InventorySessionLocal() as db:
                # 先找候选，再逐笔锁定并释放。
                request_ids = await find_expired_reservation_ids(db, BATCH_SIZE)
                for request_id in request_ids:
                    if await release_expired_reservation(db, request_id):
                        released_count += 1

            # 只记录本轮真正完成的释放，每轮间隔一秒。
            if released_count:
                logger.info("Released %d expired inventory reservations", released_count)
            await asyncio.sleep(POLL_INTERVAL_SECONDS)
    finally:
        # 进程退出时关闭本进程的数据库连接池。
        await inventory_engine.dispose()


# 允许使用 python -m 从项目根目录启动独立进程。
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    try:
        asyncio.run(run_expiry_worker())
    except KeyboardInterrupt:
        logger.info("Inventory expiry worker stopped")