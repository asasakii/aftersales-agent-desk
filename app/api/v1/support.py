"""独立的受控客服入口。开发环境使用服务端配置的令牌摘要绑定身份。"""
import hashlib
import json
import os
import secrets
from datetime import datetime, timezone
from uuid import uuid4
from pathlib import Path

from dotenv import dotenv_values

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy import select

from app.services.support_service import Ask, handle
from app.core.request_context import get_trace_id
from app.api.v1.chat import _build_agent_context
from app.core.database import AsyncSessionLocal
from app.models.order import Order
from app.models.support_review import SupportReview
from app.models.ticket import Ticket
from app.models.ticket_log import TicketLog
from app.services.aftersales_rule_service import AftersalesRuleService

router = APIRouter(prefix="/support", tags=["support"])
bearer = HTTPBearer()


# PyCharm 直接运行也读取与 Compose 相同的本地摘要文件。未配置账号时沿用本地演示模式。
_account_file = Path(__file__).resolve().parents[3] / ".env"


def account_config():
    if "SUPPORT_ACCOUNTS" in os.environ:
        return os.environ["SUPPORT_ACCOUNTS"] or "[]"
    if _account_file.is_file():
        return dotenv_values(_account_file).get("SUPPORT_ACCOUNTS", None)
    return None


# 角色和账号来自部署配置。只接受唯一匹配的令牌，拒绝同一令牌绑定多种身份。
def identity(credentials: HTTPAuthorizationCredentials = Depends(bearer)):
    digest = hashlib.sha256(credentials.credentials.encode()).hexdigest()
    accounts = json.loads(account_config() or "[]")
    found = [(role, user) for role, user, expected in accounts
             if secrets.compare_digest(digest, expected)]
    if len(found) != 1:
        raise HTTPException(401, "Invalid credential")
    role, user = found[0]
    if role not in {"customer", "reviewer"} or not isinstance(user, str) or not user.strip():
        raise HTTPException(403)
    return role, user


# 审核员只能决定通过或拒绝，不能替换原申请的订单和数量。
class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approve: StrictBool


# 普通聊天入口返回完整结果和调用顺序。
@router.post("/messages")
async def ask(body: Ask, request: Request, actor=Depends(identity)):
    return await handle(body, _build_agent_context(request).get("fulfillment_service"), actor)


# SSE 先返回接收事件，再返回结构化终态。审批对象与普通入口共用幂等键。
@router.post("/messages/stream")
async def stream(body: Ask, request: Request, actor=Depends(identity)):
    # HTTP 响应开始后的业务错误通过事件传递。
    async def events():
        yield 'event: accepted\ndata: {}\n\n'
        try:
            data = await handle(body, _build_agent_context(request).get("fulfillment_service"), actor)
            yield "event: final\ndata: " + json.dumps(data, ensure_ascii=False) + "\n\n"
        except HTTPException as exc:
            yield "event: error\ndata: " + json.dumps({"code": exc.status_code}) + "\n\n"
        except Exception:
            yield 'event: error\ndata: {"code":500}\n\n'
    return StreamingResponse(events(), media_type="text/event-stream")


# 审核员查看服务端保存的原始申请，避免仅凭用户转述做决定。
@router.get("/reviews/{key}")
async def inspect_review(key: str, actor=Depends(identity)):
    if actor[0] != "reviewer":
        raise HTTPException(403)
    async with AsyncSessionLocal() as db:
        row = await db.get(SupportReview, key)
        if not row:
            raise HTTPException(404)
        return {"order_no": row.order_no, "details": row.details,
                "status": row.status, "expires_at_utc": row.expires_at, "ticket_no": row.ticket_no}


# 只有审核员能提交决定。同一申请的审批记录、工单和日志共用一个事务。
@router.post("/reviews/{key}")
async def decide(key: str, decision: Decision, actor=Depends(identity)):
    role, reviewer = actor
    if role != "reviewer":
        raise HTTPException(403)
    async with AsyncSessionLocal.begin() as db:
        row = await db.get(SupportReview, key, with_for_update=True)
        if not row:
            raise HTTPException(404)
        if row.user_id == reviewer:
            raise HTTPException(403)
        # 已经决定的申请只返回原结果，重复请求不会再写一张工单。
        if row.status != "pending":
            return {"status": row.status, "ticket_no": row.ticket_no}
        row.reviewer = reviewer
        if row.expires_at <= datetime.now(timezone.utc).replace(tzinfo=None):
            row.status = "expired"
        elif not decision.approve:
            row.status = "rejected"
        else:
            # 审批时重新锁定订单并验证资格。批准的动作仅为建工单。
            order = await db.scalar(select(Order).where(
                Order.order_no == row.order_no, Order.user_id == row.user_id
            ).with_for_update())
            if (not order or order.user_id != row.user_id or order.order_no != row.order_no
                    or not AftersalesRuleService().evaluate(order)["resendable"]):
                raise HTTPException(409, "Eligibility changed")
            row.status = "approved"
            row.ticket_no = "TK" + uuid4().hex[:16].upper()
            db.add(Ticket(ticket_no=row.ticket_no, user_id=row.user_id, order_no=row.order_no,
                          trace_id=get_trace_id(), issue_type="resend", title="补发申请待处理", status="open",
                          description=json.dumps(row.details, ensure_ascii=False), source="agent"))
            await db.flush()
            db.add(TicketLog(ticket_no=row.ticket_no, action="active", to_status="open",
                             operator_id=reviewer, trace_id=get_trace_id(), remark="人工批准创建补发工单"))
        return {"status": row.status, "ticket_no": row.ticket_no}
