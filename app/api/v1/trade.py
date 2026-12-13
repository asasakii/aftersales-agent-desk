import asyncio
from typing import Annotated
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Request,
)

from fastapi.security import (
    HTTPAuthorizationCredentials,
    HTTPBearer,
)

from redis.exceptions import RedisError

from app.core.trade import TradeSettings
from app.schemas.trade import Purchase, Receipt
from app.services.inventory_admission_service import admit_and_enqueue


# 统一管理秒杀购买相关的 HTTP 路由。
router = APIRouter(
    prefix="/api/v1/flash-sales",
    tags=["flash-sales"],
)

# 从 Authorization 请求头中读取 Bearer Token。
# 关闭默认错误处理，由当前服务统一返回认证失败结果。
bearer = HTTPBearer(auto_error=False)


# 根据请求中的认证令牌识别购买者。
# 身份信息完全由服务端解析，客户端不能直接指定 buyer_id。
def current_buyer(
    request: Request,
    credentials: Annotated[
        HTTPAuthorizationCredentials | None,
        Depends(bearer),
    ],
) -> str:

    # 取得 Bearer Token 原文。
    token = credentials.credentials if credentials else ""

    # 使用交易服务启动时加载的身份配置验证用户。
    buyer = (
        request.app.state.settings.authenticate(token)
        if token
        else None
    )

    # 令牌缺失或认证失败时中止购买请求。
    if buyer is None:
        raise HTTPException(
            status_code=401,
            detail="invalid_token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return buyer


# 接收一次购买请求。
# 成功入队后立即返回排队回执，由库存消费者异步处理真实库存。
@router.post(
    "/{campaign_id}/purchases",
    status_code=202,
    response_model=Receipt,
)
async def purchase(
    request: Request,
    campaign_id: str,
    body: Purchase,

    # 调用身份认证依赖，得到可信购买者编号。
    buyer: Annotated[
        str,
        Depends(current_buyer),
    ],

    # 获取客户端为本次购买生成的幂等键。
    key: Annotated[
        UUID,
        Header(alias="Idempotency-Key"),
    ],
) -> Receipt:

    # 读取服务端的活动配置。
    settings: TradeSettings = request.app.state.settings

    # 用户只能购买当前部署配置允许的活动和商品。
    if (
        campaign_id != settings.campaign
        or body.sku != settings.sku
    ):
        raise HTTPException(
            status_code=404,
            detail="campaign_or_sku_not_found",
        )

    # 活动入口关闭时不允许继续提交。
    if not settings.enabled:
        raise HTTPException(
            status_code=503,
            detail="sale_disabled",
        )

    # 构造可信活动范围。
    scope = settings.scope()

    # 相同活动范围和相同幂等键生成相同的业务请求编号。
    # 不将 buyer 拼入编号，便于 Lua 识别另一个账号冒用已有请求。
    request_id = uuid5(
        NAMESPACE_URL,
        f"{scope.redis_key()}:{key.hex}",
    )

    try:

        # 限制单次 Redis 准入调用的总等待时间。
        async with asyncio.timeout(2):

            result = await admit_and_enqueue(
                request.app.state.redis,
                scope,
                request_id,

                buyer_id=buyer,
                starts_at=settings.starts,
                ends_at=settings.ends,
            )

    except (RedisError, TimeoutError, OSError) as exc:

        # 网络超时并不能说明 Redis 一定没有完成写入。
        # 提醒客户端复用原幂等键重试，避免重复发起购买。
        raise HTTPException(
            status_code=503,
            detail="outcome_unknown_retry_same_key",
            headers={"Retry-After": "1"},
        ) from exc

    # 已经成功进入队列，返回统一的排队回执。
    if result.status == "queued":
        return Receipt(
            request_id=request_id,
        )

    # 将不同的准入失败原因映射成对应的 HTTP 状态码。
    code = {
        "owner_conflict": 409,
        "purchase_limit": 409,
        "quota_exhausted": 409,
        "not_started": 409,
        "ended": 410,
        "unavailable": 503,
    }[result.status]

    raise HTTPException(
        status_code=code,
        detail=result.status,
    )