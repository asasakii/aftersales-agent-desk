from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent_log import AgentNodeLog, AgentRunLog
from app.models.chat import ChatMessage
from app.models.rag_log import RagLog

#日志服务
class AdminLogService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
    
    #取出每一条日志
    async def get_trace_detail(self, trace_id: str) -> dict:
        models = {
            "chat_messages": ChatMessage,
            "rag_logs": RagLog,
            "agent_run_logs": AgentRunLog,
            "agent_node_logs": AgentNodeLog,
        }
        
        detail = {}
        #一条一条地查找sql的表
        for key, model in models.items():
            statement = (
                select(model)
                .where(model.trace_id == trace_id)
                .order_by(model.id.asc())
            )
            result = await self.db.scalars(statement)
            detail[key] = list(result.all())
        return detail
    
    #从mysql的AgentNodeLog筛选符合参数条件的结果并返回
    async def list_agent_node_logs(
        self,
        trace_id: str | None = None,
        node_name: str | None = None,
        intent: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[AgentNodeLog]:
        #多个条件会用 AND 连接
        #某个参数是 None，就跳过它对应的筛选，其他条件照常生效
        statement = select(AgentNodeLog)

        if trace_id:
            statement = statement.where(AgentNodeLog.trace_id == trace_id)
        if node_name:
            statement = statement.where(AgentNodeLog.node_name == node_name)
        if intent:
            statement = statement.where(AgentNodeLog.intent == intent)
        if status:
            statement = statement.where(AgentNodeLog.status == status)

        statement = statement.order_by(AgentNodeLog.id.desc()).limit(limit)
        result = await self.db.scalars(statement)
        return list(result.all())
        
    #按条件筛选查找所有满足条件的运行日志
    async def list_agent_run_logs(
        self,
        trace_id: str | None = None,
        intent: str | None = None,
        status: str | None = None,
        limit: int = 20,
    ) -> list[AgentRunLog]:
        statement = select(AgentRunLog)

        if trace_id:
            statement = statement.where(AgentRunLog.trace_id == trace_id)
        if intent:
            statement = statement.where(AgentRunLog.intent == intent)
        if status:
            statement = statement.where(AgentRunLog.status == status)

        statement = statement.order_by(AgentRunLog.id.desc()).limit(limit)
        return list((await self.db.scalars(statement)).all())

    #按条件筛选rag日志
    async def list_rag_logs(
        self,
        trace_id: str | None = None,
        status: str | None = None,
        limit: int = 20,
    ) -> list[RagLog]:
        statement = select(RagLog)

        if trace_id:
            statement = statement.where(RagLog.trace_id == trace_id)
        if status:
            statement = statement.where(RagLog.status == status)

        statement = statement.order_by(RagLog.id.desc()).limit(limit)
        #取回所有匹配的模型对象
        return list((await self.db.scalars(statement)).all())