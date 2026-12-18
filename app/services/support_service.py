"""普通对话和独立查询共用的客服业务逻辑。"""
import asyncio
import hashlib
import logging
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.dialects.mysql import insert

from app.agents.fulfillment_input import parse_resend_request
from app.agents.support_graph import run_turn
from app.agents.support_tools import build_tools, owned_order
from app.core.database import AsyncSessionLocal
from app.models.support_review import SupportReview

logger = logging.getLogger(__name__)


# 每次仅处理一个明确订单。申请建工单需要客户端显式确认并提供稳定 UUID。
class Ask(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    question: str = Field(min_length=1, max_length=1000)
    order_no: str | None = Field(default=None, min_length=1, max_length=64)
    review_key: str | None = Field(default=None, max_length=36)


# 对相同购买者和申请键串行化，拒绝同键异参。
async def propose(user, body, item):
    key = hashlib.sha256(f"{user}:{UUID(body.review_key)}".encode()).hexdigest()
    details = {"sku": item.sku, "line_id": item.line_id, "quantity": item.quantity}
    async with AsyncSessionLocal.begin() as db:
        stmt = insert(SupportReview).values(
            id=key, user_id=user, order_no=body.order_no, details=details,
            status="pending", expires_at=datetime.now(timezone.utc).replace(tzinfo=None)
            + timedelta(minutes=15),
        )
        await db.execute(stmt.on_duplicate_key_update(id=SupportReview.id))
        row = await db.get(SupportReview, key, with_for_update=True)
        if (row.user_id, row.order_no, row.details) != (user, body.order_no, details):
            raise HTTPException(409, "Review key conflict")
        # 重放过期的申请不能延长有效期，也不能误报为仍在等待审核。
        if row.status == "pending" and row.expires_at <= datetime.now(timezone.utc).replace(tzinfo=None):
            row.status = "expired"
        return {"id": key, "status": row.status, "ticket_no": row.ticket_no}


# 普通和 SSE 共用身份检查、业务路由和审批条件。
async def handle(body: Ask, fulfillment, actor):
    role, user = actor
    if role != "customer":
        raise HTTPException(403)
    if body.order_no and not await owned_order(user, body.order_no):
        raise HTTPException(404, "Order unavailable")
    item = parse_resend_request(body.question)
    if body.review_key is not None:
        try:
            UUID(body.review_key)
        except ValueError:
            raise HTTPException(422, "Invalid review key")
        if not body.order_no or not item or item.needs_clarification:
            raise HTTPException(422, "Provide order, SKU or line, and quantity")

    # 只把当前客户的服务放进本轮 MCP 实例，模型不能切换调用身份。
    server = build_tools(user, body.order_no, item, fulfillment)
    try:
        async with asyncio.timeout(20):
            turn = await run_turn(server, body.order_no, item, body.question)
    except Exception as exc:
        logger.warning("Support turn failed: %s", type(exc).__name__)
        raise HTTPException(503, "客服查询暂时不可用，请稍后重试") from exc

    # 最终回复只采用真实工具结果。模型生成的承诺不会直接发送给客户。
    facts = turn["facts"]
    parts = [value["text"] for value in facts.values()]
    if turn["stop"] != "complete":
        parts.append("工具执行提前结束，请稍后补充查询。")
    if not parts:
        parts.append("未取得有效查询结果，请补充订单号或具体政策问题。")
    result = {"actions": turn["actions"], "stop": turn["stop"],
              "sources": facts.get("search_knowledge", {}).get("sources", [])}
    if body.review_key:
        if (turn["stop"] == "complete"
                and facts.get("check_aftersales", {}).get("resendable")
                and facts.get("check_resend_inventory", {}).get("status") == "available"):
            result["review"] = await propose(user, body, item)
            parts.append("建单审批状态为 " + result["review"]["status"] + "。")
        else:
            parts.append("本轮未提交建单审批。")
    result["answer"] = " ".join(parts) or "请补充订单号或具体政策问题。"
    return result
