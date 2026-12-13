import argparse
import asyncio
import logging
from uuid import uuid4

import httpx
from sqlalchemy.exc import SQLAlchemyError
from redis.asyncio import Redis
from redis.exceptions import ResponseError
from pathlib import Path

from pydantic import AnyHttpUrl, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from app.core.inventory_redis import open_inventory_redis
from app.schemas.inventory import ReserveInventoryRequest
from app.services.inventory_admission_service import InventoryAdmissionScope
from app.services.inventory_client import InventoryClient


logger = logging.getLogger(__name__)
GROUP_NAME = "inventory-reservation-workers"
# 消费者只读取库存 HTTP 配置，适用于本机和 Compose 容器。
class InventoryStreamSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[2] / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    inventory_base_url: AnyHttpUrl
    inventory_timeout_seconds: float = Field(default=3.0, gt=0, allow_inf_nan=False)
    # 仅交易活动的消费者承担 OMS 建单职责。
    create_sale_orders: bool = False
# 将 Redis Stream 中的一条购买消息转换为库存 API 的预占请求。
# 转换前检查消息是否属于当前消费者负责的活动范围，
# 防止其他租户、活动、仓库或商品的消息被错误处理。
# 将 Redis 消息内容及其原始消息编号转换成库存预占请求。
def _reservation_request(
    scope: InventoryAdmissionScope,
    fields: dict[str, str],
    message_id: str,
) -> ReserveInventoryRequest:

    # 当前消费者启动时已经指定了负责的活动范围。
    # 将这些范围信息与 Stream 消息中的实际字段进行逐项比较。
    expected_fields = {
        "tenant_id": scope.tenant_id,
        "campaign_id": scope.campaign_id,
        "warehouse_id": scope.warehouse_id,
        "sku": scope.sku,

        # 当前秒杀入口每次只允许购买一件商品。
        "quantity": "1",
    }

    # 拒绝空消息、缺少必要字段的消息，以及活动范围不匹配的消息。
    # 校验失败时抛出异常，由外层消费者决定后续重试或隔离方式。
    if not fields or any(
        fields.get(key) != value
        for key, value in expected_fields.items()
    ):
        raise ValueError(
            "Inventory Stream message does not match its scope"
        )

    # 构建库存预占请求。
    # 保留最初的业务请求 ID 和消息 ID，
    # 确保消息重投时系统仍能识别同一次准入。
    return ReserveInventoryRequest(
        request_id=fields.get("request_id"),

        # 编号来自 Redis 返回的消息信封。
        # 消费者重新认领同一条消息时，该编号保持不变。
        admission_stream_id=message_id,

        # 传递经过范围校验的活动来源。
        tenant_id=scope.tenant_id,
        campaign_id=scope.campaign_id,

        # 使用消费者配置的库存位置和商品规格。
        warehouse_id=scope.warehouse_id,
        sku=scope.sku,

        # 当前秒杀活动每次只放行一件商品。
        quantity=1,
    )


# 读取新消息或重新认领超时的待确认消息。库存结果已确定后才应答 Redis。
async def consume_inventory_stream(
    redis: Redis,
    inventory: InventoryClient,
    scope: InventoryAdmissionScope,
    consumer_name: str,
    *,
    order_http: httpx.AsyncClient | None = None,
    claim_idle_ms: int = 30_000,
) -> None:
    stream = scope.stream_key()
    try:
        # 从最早记录开始，允许处理消费者启动前已经入队的消息。
        await redis.xgroup_create(stream, GROUP_NAME, id="0-0", mkstream=True)
    except ResponseError as exc:
        if not str(exc).startswith("BUSYGROUP"):
            raise

    while True:
        batches = await redis.xreadgroup(
            GROUP_NAME,
            consumer_name,
            {stream: ">"},
            count=1,
            block=1000,
            claim_min_idle_time=claim_idle_ms,
        )
        for _, messages in batches:
            # 重新认领的记录可能带额外投递信息，本轮只需要原 ID 和字段。
            for message_id, fields, *_delivery_info in messages:
                try:
                    # 将 Redis Stream 消息转换为原来的库存预占请求。
                    request = _reservation_request(
                        scope,
                        fields,
                        message_id,
                    )

                    # 从购买消息中取出交易服务认证过的买家身份。
                    buyer = fields.get("buyer_id", "")

                    # 启用自动建单时必须存在合法买家，
                    # 避免生成无法确认归属的订单。
                    if order_http is not None and (
                            not buyer.strip()
                            or len(buyer) > 64
                    ):
                        raise ValueError("Missing buyer")

                    # 调用原有库存 API 进行真实库存预占。
                    result = await inventory.reserve(request)

                    # 只有启用自动建单的消费者才加载 OMS 服务。
                    if order_http is not None:
                        from app.services.oms_sale_service import (
                            create_sale_order,
                        )

                        # 库存拒绝时返回 None。
                        # 已预占时检查最新状态，再幂等创建订单。
                        number = await create_sale_order(
                            order_http,
                            result,
                            buyer,
                        )

                        logger.info(
                            "OMS request_id=%s order_no=%s",
                            result.request_id,
                            number,
                        )

                except (
                        httpx.HTTPError,
                        ValueError,
                        SQLAlchemyError,
                ) as exc:

                    # HTTP 超时、响应异常、数据库事务失败时，
                    # 不确认消息，保留给后续重新认领。
                    logger.warning(
                        "Inventory message left pending: id=%s error=%s",
                        message_id,
                        type(exc).__name__,
                    )

                    continue

                # 确定库存业务结果并完成必要建单后，才确认消息。
                await redis.xack(
                    stream,
                    GROUP_NAME,
                    message_id,
                )
                logger.info(
                    "Inventory message handled: id=%s request_id=%s status=%s",
                    message_id,
                    result.request_id,
                    result.status,
                )


# 启动一个活动范围的消费者，复用库存地址和已有连接配置。
async def main(scope: InventoryAdmissionScope) -> None:
    settings = InventoryStreamSettings()

    async with (
        open_inventory_redis() as redis,
        httpx.AsyncClient(
            base_url=str(settings.inventory_base_url),
            timeout=settings.inventory_timeout_seconds,
        ) as http,
    ):
        consumer_name = uuid4().hex
        # 普通库存消费者继续沿用旧逻辑。
        if not settings.create_sale_orders:
            await consume_inventory_stream(
                redis,
                InventoryClient(http),
                scope,
                consumer_name,
            )

            return

        # 秒杀交易消费者额外加载 OMS 服务。
        from app.services.oms_sale_service import reconcile_loop
        from app.core.oms_database import oms_engine

        try:

            # 同时运行购买消息消费和待支付订单核对。
            async with asyncio.TaskGroup() as tasks:

                # 任务一：周期性检查订单是否到期或释放。
                tasks.create_task(
                    reconcile_loop(http)
                )

                # 任务二：持续消费购买消息并创建订单。
                tasks.create_task(
                    consume_inventory_stream(
                        redis,
                        InventoryClient(http),
                        scope,
                        consumer_name,
                        order_http=http,
                    )
                )

        finally:

            # 消费者进程退出时释放 OMS 数据库连接池。
            await oms_engine.dispose()

# 读取活动范围参数，并启动独立进程。
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Consume an inventory reservation Stream")
    parser.add_argument("--tenant-id", required=True)
    parser.add_argument("--campaign-id", required=True)
    parser.add_argument("--warehouse-id", required=True)
    parser.add_argument("--sku", required=True)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)
    try:
        asyncio.run(main(InventoryAdmissionScope(**vars(args))))
    except KeyboardInterrupt:
        logger.info("Inventory Stream consumer stopped")
