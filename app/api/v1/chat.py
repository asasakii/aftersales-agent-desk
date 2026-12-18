from fastapi import APIRouter, Depends, Request, HTTPException
from sqlalchemy import select
from app.models.chat import ChatSession
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.graph import build_agent_graph
from app.agents.state import AgentContext
from app.core.config import settings
from app.core.database import get_db
from app.core.response import ApiResponse, success_response

import json

from app.core.request_context import get_trace_id
from app.models.agent_log import AgentRunLog

from app.schemas.chat import (
    ChatSessionResponse,
    CreateChatSessionRequest,
    SendMessageRequest,
)
from app.services.chat_service import ChatService
from app.services.fulfillment_availability_service import FulfillmentAvailabilityService
from app.core.exceptions import AppException
from app.schemas.chat import ChatMessageResponse
#响应类 `EventSourceResponse(event_generator())` 接收一个异步生成器，并把它交出的 event 和 data 编码为 SSE
from sse_starlette import EventSourceResponse
from collections.abc import AsyncIterator

router = APIRouter(prefix="/chat", tags=["chat"])


# 从应用状态复用已配置的上游客户端，为本轮图运行准备只读履约服务。
def _build_agent_context(http_request: Request) -> AgentContext:
    app_state = http_request.app.state
    oms_client = getattr(app_state, "oms_client", None)
    inventory_client = getattr(app_state, "inventory_client", None)
    warehouse_id = settings.inventory_warehouse_id
    if oms_client is None or inventory_client is None or warehouse_id is None:
        return {}

    return {
        "fulfillment_service": FulfillmentAvailabilityService(
            oms_client, inventory_client, warehouse_id=warehouse_id
        )
    }

# 在读取会话历史、检查点或开始发送 SSE 前校验所有权。
async def _chat_context(http_request: Request, body: SendMessageRequest, db: AsyncSession):
    context = _build_agent_context(http_request)
    user = getattr(http_request.state, "support_user", None)
    if user is None:
        if body.review_key is not None:
            raise HTTPException(403, "Support authentication required")
        return context

    session = await db.scalar(select(ChatSession).where(
        ChatSession.session_id == body.session_id, ChatSession.user_id == user
    ))
    if not session or session.user_id != user or session.session_id != body.session_id:
        raise HTTPException(404, "Session unavailable")
    if len(body.content) > 1000:
        raise HTTPException(422, "Message too long")
    context.update(support_user=user, review_key=body.review_key)
    return context


#保存一条运行日志 把这次运行的结果写进 MySQL 的业务日志
async def _save_agent_run(
    db: AsyncSession,
    request: SendMessageRequest,
    *, # * 表示后面的参数必须写名字来传 因为它们可以是None
    result: dict | None = None,
    error_message: str | None = None,
) -> None:
    state = result or {} # result是Agent 跑完整张图后得到的状态字典
    db.add(AgentRunLog(
        trace_id=get_trace_id(),
        session_id=request.session_id,
        user_message=request.content,
        intent=state.get("intent"),
        order_no=state.get("order_no"),
        ticket_no=state.get("ticket_no"),
        answer=state.get("answer"),
        state_json=json.dumps(result, ensure_ascii=False, default=str)
        if result is not None else None,
        status="success" if result is not None else "failed",
        error_message=error_message,
    ))
    #把本次 HTTP 请求的信息和 Agent 跑完后的结果合在一起p
    #构造一条 AgentRunLog，准备写入 MySQL 的 agent_run_logs 表
    await db.commit()


#创建聊天会话的 HTTP 入口
@router.post("/sessions", response_model=ApiResponse[ChatSessionResponse])
async def create_chat_session(
    http_request: Request,
    request: CreateChatSessionRequest,
    db: AsyncSession = Depends(get_db),
):
    service = ChatService(db)
    # 禁止以其他客户的名字建立新会话。
    user = getattr(http_request.state, "support_user", None)
    if user:
        if request.user_id not in (None, user):
            raise HTTPException(403)
        request = request.model_copy(update={"user_id": user})
    session = await service.create_session(request)

    data = ChatSessionResponse(
        id=session.id,
        session_id=session.session_id,
        user_id=session.user_id,
        channel=session.channel,
        status=session.status,
        create_at=session.created_at,
    )
    return success_response(data)



@router.post("/messages", response_model=ApiResponse[ChatMessageResponse])
async def send_message(
    http_request: Request,
    request: SendMessageRequest,
    db: AsyncSession = Depends(get_db),
):
    service = ChatService(db)
    """
    app_state = http_request.app.state
    try:
        saver = app_state.agent_checkpointer
    except AttributeError:
        saver = None
    等价于
    saver = getattr(http_request.app.state, "agent_checkpointer", None)
    """
    saver = getattr(http_request.app.state, "agent_checkpointer", None)

    try:
        question, reply, result = await service.send_message(
            request, checkpointer=saver, agent_context=await _chat_context(http_request, request, db)
        )
    except ValueError as exc:
        raise AppException(
            message=str(exc), code=400, status_code=400
        ) from exc

    data = ChatMessageResponse(
        session_id=request.session_id,
        user_message_id=question.id,
        assistant_message_id=reply.id,
        assistant_content=reply.content,
        intent=result.get("intent"),
        intent_reason=result.get("intent_reason"),
        intent_classifier=result.get("intent_classifier"),
        order_no=result.get("order_no"),
        ticket_no=result.get("ticket_no"),
        review=result.get("review"),
        tool_stop=result.get("tool_stop"),
        requires_human_review=bool(
            (result.get("aftersales_result") or {}).get("requires_human_review")
        ),
        sources=result.get("sources") or [],
        actions=result.get("actions") or [],
    )
    return success_response(data)


async def _chat_sse_events(
    events: AsyncIterator[dict],
    allowed_types: set[str],
) -> AsyncIterator[dict]:
    try:
        async for event in events:
            event_type = event["type"]
            if event_type not in allowed_types:
                continue

            payload = {
                key: value
                for key, value in event.items()
                if key != "type"
            }
            yield {
                "event": event_type,
                "data": json.dumps(payload, ensure_ascii=False),
            }
    except HTTPException as exc:
        yield {"event": "error", "data": json.dumps({"code": exc.status_code, "message": exc.detail})}
    except ValueError as exc:
        yield {
            "event": "error",
            "data": json.dumps({"message": str(exc)}, ensure_ascii=False),
        }


@router.post("/messages/stream")
async def send_message_stream(
    http_request: Request,
    request: SendMessageRequest,
    db: AsyncSession = Depends(get_db),
):
    service = ChatService(db)
    # 开启受控模式后两个流式地址共用带权限检查的 Agent 图。
    if getattr(http_request.state, "support_user", None) or request.review_key is not None:
        return await send_agent_message_stream(http_request, request, db)
    events = service.stream_message(request)
    return EventSourceResponse(
        _chat_sse_events(events, {"sources", "token", "done"})
    )


@router.post("/agent/messages/stream")
async def send_agent_message_stream(
    http_request: Request,
    request: SendMessageRequest,
    db: AsyncSession = Depends(get_db),
):
    service = ChatService(db)
    saver = getattr(http_request.app.state, "agent_checkpointer", None)
    events = service.stream_agent_message(
        request, checkpointer=saver, agent_context=await _chat_context(http_request, request, db)
    )
    return EventSourceResponse(
        _chat_sse_events(events, {"intent", "sources", "token", "done", "final"})
    )
"""
@router.post("/messages/stream")
async def send_message_stream(
    request: SendMessageRequest,
    db: AsyncSession = Depends(get_db),
):
    service = ChatService(db)

    async def event_generator():
        try:
            async for event in service.stream_message(request):
                event_type = event["type"]
                if event_type not in {"sources", "token", "done"}:
                    continue

                payload = {
                    key: value
                    for key, value in event.items()
                    if key != "type"
                }
                yield {
                    "event": event_type,
                    "data": json.dumps(payload, ensure_ascii=False),
                }
        except ValueError as exc:
            yield {
                "event": "error",
                "data": json.dumps({"message": str(exc)}, ensure_ascii=False),
            }
    #Python 字典  ── json.dumps() ──→  JSON 字符串
    #Python 字典  ←── json.loads() ──  JSON 字符串

    return EventSourceResponse(event_generator())
    #外层每从生成器取到一条事件，就可以把它发给客户端
"""


#接收用户消息并运行 Agent 让 Agent 处理这条消息
@router.post("/agent/messages", response_model=ApiResponse[dict])
async def send_agent_message(
    http_request: Request,
    request: SendMessageRequest,
    db: AsyncSession = Depends(get_db),
):
    # 原调试入口允许指定任意 thread_id。受控模式只返回当前客户的公开响应字段。
    if getattr(http_request.state, "support_user", None) or request.review_key is not None:
        response = await send_message(http_request, request, db)
        return success_response(response.data.model_dump())
    try:
        saver = getattr(http_request.app.state, "agent_checkpointer", None)
        graph = build_agent_graph(db, checkpointer=saver)
        result = await graph.ainvoke(
            {
                "session_id": request.session_id,
                "user_message": request.content,
                "order": None,
                "aftersales_result": None,
                "ticket_no": None,
                "sources": [],
            },
            # 让HTTP 路由用 session_id 找回会话状态
            config={"configurable": {"thread_id": request.session_id}},
        )
        
    except Exception as exc:
        try:
            await db.rollback() # 回滚这个数据库会话里尚未提交的事务
            await _save_agent_run(db, request, error_message=str(exc))
        except Exception as log_error: # 接住回滚或写日志时产生的第二个异常
            exc.add_note(f"Failed to save Agent run log: {log_error}")
        raise

    await _save_agent_run(db, request, result=result)
    return success_response(result)

"""
@router.post("/agent/messages", response_model=ApiResponse[dict])
async def send_agent_message(
    request: SendMessageRequest,
    db: AsyncSession = Depends(get_db),
):
    graph = build_agent_graph(db)
    result = await graph.ainvoke({
        "session_id": request.session_id,
        "user_message": request.content,
        "sources": [],
    })
    return success_response(result)
"""
