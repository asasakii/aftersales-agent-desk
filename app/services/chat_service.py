from uuid import uuid4
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.chat import ChatSession, ChatMessage

#参数类型标注
from langgraph.checkpoint.base import BaseCheckpointSaver

from app.agents.graph import build_agent_graph, stream_agent_graph #构建一张使用当前数据库会话的图
from app.core.request_context import get_trace_id #读取当前请求的追踪编号
from app.schemas.chat import CreateChatSessionRequest, SendMessageRequest
from app.agents.state import AgentContext, AgentState

from collections.abc import AsyncIterator
from app.services.rag_service import RagService

class ChatService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        
    #生成业务编号
    async def create_session(
        self, request: CreateChatSessionRequest
    ) -> ChatSession:
        session = ChatSession(
            session_id=str(uuid4()),
            user_id=request.user_id,
            channel=request.channel,
            status="active",
        )
        self.db.add(session)
        await self.db.commit()
        await self.db.refresh(session)
        return session
        
    #筛选并读取最近消息
    """
    result = await self.db.execute(statement)
    messages = list(result.scalars().all())
    messages.reverse()
    """
    async def get_recent_messages(
        self, session_db_id: int, limit: int = 6
    ) -> list[dict]:
        statement = (
            select(ChatMessage)
            .where(ChatMessage.session_id == session_db_id)
            .order_by(ChatMessage.id.desc())
            .limit(limit)
        )
        #desc倒序是为了选中最新的几条，`reverse()` 是为了把选中的几条按对话顺序读
        messages = list((await self.db.scalars(statement)).all())
        #messages.reverse() 把消息列表的顺序原地倒过来
        messages.reverse()

        return [
            {
                "role": message.role,
                "content": message.content,
                "create_at": (
                    message.created_at.isoformat() #时间字符串
                    if message.created_at is not None
                    else None
                ),
            }
            for message in messages
        ]


    async def list_session_messages(
        self,
        session_id: str,
        *,
        limit: int,
        before_id: int | None = None,
    ) -> list[ChatMessage]:
        statement = (
            select(ChatMessage)
            .join(ChatSession, ChatMessage.session_id == ChatSession.id)
            .where(ChatSession.session_id == session_id)
            .order_by(ChatMessage.id.desc())
            .limit(limit)
        )

        if before_id is not None:
            statement = statement.where(ChatMessage.id < before_id)

        result = await self.db.scalars(statement)
        return list(result.all())


    #去mysql中取得会话后构建agentstate并返回
    async def _prepare_agent_turn(
        self, request: SendMessageRequest
    ) -> tuple[int, AgentState]:
        statement = select(ChatSession).where(
            ChatSession.session_id == request.session_id
        )
        session = (await self.db.scalars(statement)).one_or_none()
        if session is None:
            raise ValueError("会话不存在")

        state: AgentState = {
            "session_id": session.session_id,
            "user_id": session.user_id,
            "user_message": request.content,
            "recent_messages": await self.get_recent_messages(session.id),
            "order": None,
            "aftersales_result": None,
            "ticket_no": None,
            "sources": [],
        }
        return session.id, state
    
    #把本轮问答保存到 MySQL
    async def _save_agent_turn(
        self, session_db_id: int, content: str, result: dict
    ) -> tuple[ChatMessage, ChatMessage]:
        trace_id = get_trace_id()
        question = ChatMessage(
            session_id=session_db_id,
            role="user",
            content=content,
            message_type="text",
            trace_id=trace_id,
        )
        reply = ChatMessage(
            session_id=session_db_id,
            role="assistant",
            content=result.get("answer", "抱歉，我暂时无法处理这个问题，请稍后再试。"),
            message_type="text",
            trace_id=trace_id,
        )
        self.db.add_all([question, reply])
        await self.db.commit()
        await self.db.refresh(question)
        await self.db.refresh(reply)
        return question, reply
    
    #接收会话编号和客户新消息，查出这段会话的历史，让 Agent 生成答复，再把本轮问答保存到 MySQL。
    async def send_message(
        self,
        request: SendMessageRequest,
        *,
        checkpointer: BaseCheckpointSaver | None = None,
        agent_context: AgentContext | None = None,
    ) -> tuple[ChatMessage, ChatMessage, dict]:
        session_db_id, state = await self._prepare_agent_turn(request)
        graph = build_agent_graph(self.db, checkpointer=checkpointer)
        config = {"configurable": {"thread_id": str(session_db_id)}}
        # 应用服务只在本轮运行时传给节点。
        result = await graph.ainvoke(state, config=config, context=agent_context)

        question, reply = await self._save_agent_turn(
            session_db_id, request.content, result
        )
        return question, reply, result
    
    #处理一轮流式 Agent 聊天
    #它接收会话编号和客户新消息，把 Agent 的意图识别进度先交给外层
    #等图跑完，再把本轮问答保存到 MySQL，并交出一条带消息 ID 的最终结果
    async def stream_agent_message(
        self,
        request: SendMessageRequest,
        *,
        checkpointer: BaseCheckpointSaver | None = None,
        agent_context: AgentContext | None = None,
    ) -> AsyncIterator[dict]:
        session_db_id, state = await self._prepare_agent_turn(request)
        graph = build_agent_graph(self.db, checkpointer=checkpointer)
        config = {"configurable": {"thread_id": str(session_db_id)}}

        # 流式与普通问答共用同一份应用上下文。
        async for event in stream_agent_graph(graph, state, config, context=agent_context):
            event_type = event["type"]
            if event_type in {"intent", "sources", "token"}:
                yield event
            elif event_type == "result":
                result = event["state"]
                question, reply = await self._save_agent_turn(
                    session_db_id, request.content, result
                )
                intent = result.get("intent")
                end_type = "done" if intent == "rag_qa" else "final"
                yield {
                    "type": end_type,
                    "user_message_id": question.id,
                    "assistant_message_id": reply.id,
                    "intent": intent,
                    "intent_reason": result.get("intent_reason"),
                    "intent_classifier": result.get("intent_classifier"),
                    "review": result.get("review"),
                    "tool_stop": result.get("tool_stop"),
                    "actions": result.get("actions") or [],
                    "order_no": result.get("order_no"),
                    "ticket_no": result.get("ticket_no"),
                    "requires_human_review": bool(
                        (result.get("aftersales_result") or {}).get("requires_human_review")
                    ),
                    "answer": reply.content,
                    "sources": result.get("sources") or [],
                }
    """
    #接收会话编号和客户新消息，查出这段会话的历史，让 Agent 生成答复，再把本轮问答保存到 MySQL。
    async def send_message(
        self,
        request: SendMessageRequest,
        *,
        checkpointer: BaseCheckpointSaver | None = None,
    ) -> tuple[ChatMessage, ChatMessage, dict]:
        statement = select(ChatSession).where(
            ChatSession.session_id == request.session_id
        )
        session = (await self.db.scalars(statement)).one_or_none()
        if session is None:
            raise ValueError("会话不存在")

        recent_messages = await self.get_recent_messages(session.id)
        trace_id = get_trace_id()

        #准备存进 MySQL 的客户消息
        question = ChatMessage(
            session_id=session.id,
            role="user",
            content=request.content,
            message_type="text",
            trace_id=trace_id,
        )
        self.db.add(question)
        await self.db.flush() #分配id

        #先接上存档组件。它可以服务很多段对话。
        graph = build_agent_graph(self.db, checkpointer=checkpointer)
        #Agent 处理这句话后返回的结果
        result = await graph.ainvoke(
            {
                "session_id": session.session_id,
                "user_id": session.user_id,
                "user_message": request.content,
                "recent_messages": recent_messages,
                "order": None,
                "aftersales_result": None,
                "ticket_no": None,
                "sources": [],
            },
            #指定用哪份检查点。这句话属于第 session.id 段对话。
            config={"configurable": {"thread_id": str(session.id)}},
        )

        reply = ChatMessage(
            session_id=session.id,
            role="assistant",
            content=result.get("answer", "抱歉，我暂时无法处理这个问题，请稍后再试。"),
            message_type="text",
            trace_id=trace_id,
        )
        self.db.add(reply)
        await self.db.commit()
        await self.db.refresh(question)
        await self.db.refresh(reply)
        return question, reply, result
    
    客户原话 ──→ question：保存「客户说了什么」
    │
    └──────→ Agent ──→ result["answer"] ──→ reply：保存「客服怎么答」

    随后 commit() 提交两条消息
    """
    """
    stream_message() 用于边生成边显示知识库回答
    stream_agent_message() 用于边执行边报告 Agent 的处理进度
    """
    #流式消息
    async def stream_message(
        self, request: SendMessageRequest
    ) -> AsyncIterator[dict]:
        statement = select(ChatSession).where(
            ChatSession.session_id == request.session_id
        )
        session = (await self.db.scalars(statement)).one_or_none()
        if session is None:
            raise ValueError("Chat session not found")

        session_db_id = session.id
        trace_id = get_trace_id()
        sources: list[dict] = []
        answer_parts: list[str] = []

        rag_service = RagService(self.db)
        async for event in rag_service.stream_answer(
            query=request.content, top_k=5
        ):
            event_type = event["type"]

            #知识库检索到的引用资料，例如一条退货运费政策
            if event_type == "sources":
                sources = event["sources"]
                yield {"type": "sources", "sources": sources}

            #一小段正在生成的回答
            elif event_type == "token":
                content = event["content"]
                answer_parts.append(content)
                yield {"type": "token", "content": content}

            #上游已经发完回答片段
            elif event_type == "done":
                question = ChatMessage(
                    session_id=session_db_id,
                    role="user",
                    content=request.content,
                    message_type="text",
                    trace_id=trace_id,
                )
                reply = ChatMessage(
                    session_id=session_db_id,
                    role="assistant",
                    content="".join(answer_parts),
                    message_type="text",
                    trace_id=trace_id,
                )
                self.db.add_all([question, reply])
                await self.db.commit()
                await self.db.refresh(question)
                await self.db.refresh(reply)

                yield {
                    "type": "done",
                    "user_message_id": question.id,
                    "assistant_message_id": reply.id,
                    "sources": sources,
                }
                return
