import asyncio
import logging
from datetime import timedelta
from uuid import UUID

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.core.inventory_database import InventorySessionLocal, inventory_engine
from app.core.inventory_redis import open_inventory_redis
from app.models.inventory_stock import InventoryQuotaRestoreOutbox as Event
from app.models.inventory_stock import InventoryReservation
from app.services.inventory_admission_service import InventoryAdmissionScope
from app.services.inventory_reservation_service import _inventory_utc_now

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 8
LEASE_SECONDS = 30

# 只允许原来占用该名额的消息回补一次。全部读取、判断和写入在 Redis 内完成。
RESTORE_LUA = """
local key = KEYS[1]
local request = "request:" .. ARGV[1]
local marker = "restored:" .. ARGV[1]

-- 活动 Hash 到期后绝不重建。重新初始化后，旧事件也必须匹配原消息编号。
if redis.call("EXISTS", key) == 0 then return "missing" end
local original = redis.call("HGET", key, request)
if not original or original ~= ARGV[2] then return "mismatch" end

-- 可能上次已经写入 Redis，只是没有收到响应。
if redis.call("HGET", key, marker) == original then return "duplicate" end

-- 当前准入协议只放行单件请求。发现异常余额时停止，交人工排查。
local raw = redis.call("HGET", key, "remaining")
if not raw or not string.match(raw, "^%d+$") then return "invalid" end
local n = tonumber(raw)
if n >= 2147483647 then return "invalid" end

-- 一次写入余额和回补标记。保留原请求编号，避免旧请求重试重新排队。
redis.call("HSET", key, "remaining", n + 1, marker, original)
return "restored"
"""


# 用一个短事务领取一条事件。提交后释放行锁，再访问 Redis。
async def claim_one() -> tuple[UUID, int, InventoryAdmissionScope, str] | None:
    async with InventorySessionLocal.begin() as db:
        now = await _inventory_utc_now(db)
        event = await db.scalar(
            select(Event)
            .where(Event.status == "pending", Event.next_attempt_at <= now)
            .order_by(Event.next_attempt_at, Event.request_id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if event is None:
            return None

        # 预占记录保留到所有回补任务处理结束。缺少凭据时不能凭空增加名额。
        source = await db.get(InventoryReservation, event.request_id)
        scope = InventoryAdmissionScope(
            event.tenant_id, event.campaign_id, event.warehouse_id, event.sku
        )
        if (
            source is None or not source.admission_stream_id
            or (source.tenant_id, source.campaign_id, source.warehouse_id, source.sku)
            != (event.tenant_id, event.campaign_id, event.warehouse_id, event.sku)
            or source.quantity != 1 or event.quantity != 1
            or not (
                source.settlement_status == "released"
                or source.status in ("stock_not_found", "insufficient_stock")
            )
            or event.attempt_count >= MAX_ATTEMPTS
        ):
            event.status = "failed"
            event.last_error = "Invalid source or exhausted lease attempts"
            event.processed_at = now
            logger.error("Quota restore requires review request_id=%s", event.request_id)
            return None

        # 暂借 next_attempt_at 表示最早重新领取时间。进程崩溃后可重新领取。
        # attempt_count 同时作为本轮编号，防止迟到的旧进程覆盖新结果。
        event.attempt_count += 1
        event.next_attempt_at = now + timedelta(seconds=LEASE_SECONDS)
        return event.request_id, event.attempt_count, scope, source.admission_stream_id


# 锁住原事件并核对领取轮次。只有当前持有者才能写回最终状态或安排重试。
async def finish(request_id: UUID, attempt: int, outcome: str) -> None:
    async with InventorySessionLocal.begin() as db:
        event = await db.get(Event, request_id, with_for_update=True)
        if event is None or event.status != "pending" or event.attempt_count != attempt:
            return

        now = await _inventory_utc_now(db)
        if outcome in ("restored", "duplicate"):
            event.status = "processed"
            event.last_error = None
        elif outcome in ("missing", "mismatch"):
            # 活动已结束或绑定不一致时不写 Redis，留下原因供后续对账。
            event.status = "skipped"
            event.last_error = outcome
        elif outcome != "invalid" and attempt < MAX_ATTEMPTS:
            # 网络错误等暂时故障只保存异常类型，避免把连接信息写入数据库。
            delay = min(60, 2 ** (attempt - 1))
            event.next_attempt_at = now + timedelta(seconds=delay)
            event.last_error = outcome
        else:
            event.status = "failed"
            event.last_error = outcome

        if event.status != "pending":
            event.processed_at = now
        status = event.status

    # 退出事务后再记录日志，避免提交失败时误报完成。
    level = logging.INFO if status == "processed" else logging.WARNING
    logger.log(level, "Quota restore request_id=%s attempt=%s result=%s status=%s",
               request_id, attempt, outcome, status)


# 执行一次投递。即使 Redis 写成功而回执丢失，重试仍使用同一请求编号。
async def process_one(redis: Redis) -> bool:
    task = await claim_one()
    if task is None:
        return False
    request_id, attempt, scope, stream_id = task
    try:
        # 超时只表示本次没有拿到确定结果。后续重试由 Lua 检查回补标记。
        async with asyncio.timeout(5):
            outcome = await redis.eval(
                RESTORE_LUA, 1, scope.redis_key(), request_id.hex, stream_id
            )
    except (RedisError, TimeoutError, OSError, ValueError) as exc:
        outcome = type(exc).__name__
    await finish(request_id, attempt, outcome)
    return True


# 常驻后台进程。空闲时让出 CPU，数据库暂时不可用时等待后再连接。
async def main() -> None:
    try:
        async with open_inventory_redis() as redis:
            while True:
                try:
                    if not await process_one(redis):
                        await asyncio.sleep(1)
                except SQLAlchemyError as exc:
                    logger.warning("Quota restore database error=%s", type(exc).__name__)
                    await asyncio.sleep(2)
    finally:
        await inventory_engine.dispose()


# 供 Compose 使用 python -m 启动，收到 SIGINT 后正常退出。
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Quota restore worker stopped")
