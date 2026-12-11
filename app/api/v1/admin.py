from fastapi import APIRouter, Depends, Query
#`Query(default=20, ge=1, le=200)` 声明 HTTP 默认取 20 条，允许范围为 1 到 200
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import ApiResponse, success_response
from app.services.admin_log_service import AdminLogService
from app.schemas.admin import AgentNodeLogResponse, TraceLogDetailResponse, AgentRunLogResponse, RagLogResponse

router = APIRouter(prefix="/admin", tags=["admin"])

#按节点名、执行状态等条件筛选 Agent 的节点日志，比如查「最近 20 条失败的回复审查记录」
@router.get("/logs/agent-nodes", response_model=ApiResponse[list[AgentNodeLogResponse]])
async def list_agent_node_logs(
    trace_id: str | None = None,
    node_name: str | None = None,
    intent: str | None = None,
    status: str | None = None,
    limit: int = Query(default=20, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
):
    logs = await AdminLogService(db).list_agent_node_logs(
        trace_id=trace_id,
        node_name=node_name,
        intent=intent,
        status=status,
        limit=limit,
    )
    data = [
        AgentNodeLogResponse.model_validate(log, from_attributes=True)
        for log in logs
    ]
    return success_response(data)

#筛选 Agent 的整次运行记录，例如查失败的售后请求，
@router.get("/logs/agent-runs", response_model=ApiResponse[list[AgentRunLogResponse]])
async def list_agent_run_logs(
    trace_id: str | None = None,
    intent: str | None = None,
    status: str | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
):
    logs = await AdminLogService(db).list_agent_run_logs(
        trace_id = trace_id,
        intent = intent,
        status = status,
        limit = limit,
    )
    data = [AgentRunLogResponse.model_validate(log, from_attributes=True) for log in logs]
    return success_response(data)

#筛选知识库问答记录，例如查某次请求的检索和回答情况
@router.get("/logs/rag", response_model=ApiResponse[list[RagLogResponse]])
async def list_rag_logs(
    trace_id: str | None = None,
    status: str | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
):
    logs = await AdminLogService(db).list_rag_logs(
        trace_id=trace_id,
        status=status,
        limit=limit,
    )
    data = [RagLogResponse.model_validate(log, from_attributes=True) for log in logs]
    return success_response(data)

#用一个请求的追踪编号，把这次请求相关的聊天消息、知识库问答日志、Agent 运行日志和各节点日志一起查出来。
@router.get(
    "/logs/traces/{trace_id}",
    response_model=ApiResponse[TraceLogDetailResponse],
)
async def get_trace_detail(
    trace_id: str,
    db: AsyncSession = Depends(get_db),
):
    detail = await AdminLogService(db).get_trace_detail(trace_id)
    data = TraceLogDetailResponse.model_validate(
        {"trace_id": trace_id, **detail},
        from_attributes=True,
    )
    return success_response(data)