"""	做一步工作的函数，比如查询订单、判断售后资格、创建工单。"""
import re #`re.compile(r"ORDER\d+")` 会创建一个可重复使用的正则对象

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.state import AgentState
from app.schemas.order import OrderResponse
from app.services.order_service import OrderService

from app.services.aftersales_rule_service import AftersalesRuleService
from app.schemas.ticket import CreateTicketRequest
from app.services.ticket_service import TicketService
from app.services.rag_service import RagService

import json
import logging
from time import perf_counter

from app.core.request_context import get_trace_id
from app.models.agent_log import AgentNodeLog

from app.core.config import settings
from app.core.llm import create_chat_model

from app.agents.guardrails import ResponseGuard
from app.core.database import AsyncSessionLocal

from collections.abc import Awaitable, Callable
from langchain_core.runnables import RunnableConfig #配置类型
from langgraph.config import get_stream_writer
#在图节点里调用 write = get_stream_writer() 会拿到一个可调用对象
#`write({"type": "token", "content": "运费"})` 把这条字典送进图的 custom 事件流
from app.models.order import Order
from app.models.ticket import Ticket


ORDER_NO_PATTERN = re.compile(r"\b[A-Z]{2,}[A-Z0-9_-]*\d+[A-Z0-9_-]*\b")
ORDER_KEYWORDS = ("订单", "物流", "到哪", "状态", "发货", "签收")
TICKET_KEYWORDS = ("转人工", "人工客服", "投诉", "工单")
AFTERSALES_KEYWORDS = ("退款", "退货", "换货", "补发", "售后", "丢失", "没收到")
POLICY_KEYWORDS = ("政策", "规则", "运费", "退货", "退款", "换货", "补发")
FOLLOW_UP_PREFIXES = ("那", "这单", "这笔订单", "这个订单", "这个包裹", "刚才", "还能", "它")
GENERAL_POLICY_KEYWORDS = ("政策", "规则", "运费")

logger = logging.getLogger(__name__)

ALLOWED_INTENTS = ("order_query", "aftersales_check", "rag_qa", "ticket_create", "clarify")
RULE_INTENT_REASONS = {
    "order_query": "识别到订单号和订单查询诉求。",
    "aftersales_check": "识别到订单号和售后诉求。",
    "rag_qa": "识别到通用售后政策问题。",
    "ticket_create": "识别到转人工、投诉或创建工单的诉求。",
    "clarify": "信息不足，请补充想办理的事项。",
}
INTENT_PROMPT = (
    "判断跨境电商客服消息的意图，只返回 JSON。"
    "reason 用一句简短中文说明分类依据。"
    '{"intent": "order_query", "reason": "客户询问订单物流。"}'
    "order_query 是查询订单状态、物流或支付；"
    "aftersales_check 是判断某笔订单能否退款、换货或者补发；"
    "rag_qa 是咨询一般政策或规则；"
    "ticket_create 是请求转人工、投诉或开工单；"
    "clarify 是信息不足。"
)

class AgentNodes:
    def __init__(self, db: AsyncSession):
        self.order_service = OrderService(db)
        self.ticket_service = TicketService(db)
        self.db = db
        
    #整条消息是不是在单独提供订单号？
    def _order_no_only(self, text: str) -> str | None:
        normalized = re.sub(r"\s+", "", text.upper())
        normalized = re.sub(
            r"^(?:订单号|ORDER_NO)[:：]?", "", normalized, count=1
        )
        match = ORDER_NO_PATTERN.fullmatch(normalized)
        return match.group(0) if match else None
    
    #把已有的两种提取方式放在一起
    def _extract_order_no(self, text: str) -> str | None:
        order_no = self._order_no_only(text)
        if order_no is not None:
            return order_no

        match = ORDER_NO_PATTERN.search(text.upper())
        return match.group(0) if match else None
    
    #通过消息记录去找order_no订单号
    def _find_recent_user_order_no(
        self, recent_messages: list[dict]
    ) -> str | None:
        for message in reversed(recent_messages):
            if message.get("role") != "user":
                continue

            content = message.get("content") or ""
            order_no = self._extract_order_no(content)
            if order_no is not None:
                return order_no

        return None
        
    #客户这次只给了订单号，是在补哪一个先前的诉求？
    def _classify_order_no_follow_up(
        self, state: AgentState
    ) -> AgentState | None:
        order_no = self._order_no_only(state["user_message"])
        if order_no is None:
            return None

        for message in reversed(state.get("recent_messages", [])):
            #找最新的客户消息
            if message.get("role") != "user":
                continue
            #跳过订单号，找诉求
            content = message.get("content") or ""
            if self._order_no_only(content):
                continue

            if any(word in content for word in AFTERSALES_KEYWORDS):
                intent = "aftersales_check"
                reason = "本轮补充了订单号，继续处理上一轮的售后诉求。"
            elif any(word in content for word in ORDER_KEYWORDS):
                intent = "order_query"
                reason = "本轮补充了订单号，继续处理上一轮的订单查询。"
            elif any(word in content for word in TICKET_KEYWORDS):
                intent = "ticket_create"
                reason = "本轮补充了订单号，继续处理上一轮的人工处理诉求。"
            else:
                continue

            return {
                "intent": intent,
                "order_no": order_no,
                "intent_classifier": "context",
                "intent_reason": reason,
            }

        return None
        

    #首次会话的explicit_order_no会写入state的order_no和recent_order_no
    #决定当前订单号的方法 上下文节点
    async def _build_context_node(self, state: AgentState) -> AgentState:
        message = state["user_message"].strip()
        explicit_order_no = self._extract_order_no(message)
        recent_order_no = state.get("recent_order_no")
        """
        match = ORDER_NO_PATTERN.search(message.upper()) #从客户消息筛出订单号
        explicit_order_no = self._order_no_only(message) or (
            match.group(0) if match else None
        )#左边返回 None 时，才看右边
        """
        # 这句话的开头像不像接着问
        starts_like_follow_up = message.startswith(FOLLOW_UP_PREFIXES)
        # 这句话的任意位置有没有订单或售后关键词
        mentions_order_topic = any(
            word in message for word in ORDER_KEYWORDS + AFTERSALES_KEYWORDS
        )
        # 这句话的任意位置有没有通用政策关键词
        asks_general_policy = any(
            word in message for word in GENERAL_POLICY_KEYWORDS
        )

        needs_previous_order = ( # 这一次要不要借用上次的订单号
            explicit_order_no is None
            and starts_like_follow_up
            and mentions_order_topic
            and not asks_general_policy
        )
        from_history = False
        #如果需要订单号，且最近订单号为none
        if needs_previous_order and recent_order_no is None:
            recent_order_no = self._find_recent_user_order_no(
                state.get("recent_messages", []) #从最近的文本消息中找订单号
            )
            from_history = recent_order_no is not None

        #这句话需要参考之前的订单且上下文里确实有一个订单号
        memory_used = needs_previous_order and recent_order_no is not None
        order_no = recent_order_no if memory_used else explicit_order_no

        memory_reason = None
        if memory_used:
            source = "本会话的客户消息" if from_history else "会话检查点"
            memory_reason = f"从{source}找回订单号 {recent_order_no}。"

        return {
            "order_no": order_no,
            "recent_order_no": explicit_order_no or recent_order_no,
            "is_follow_up": starts_like_follow_up,
            "memory_used": memory_used,
            "memory_reason": memory_reason,
            "actions": [],
        }

    #客户意图识别
    async def _classify_intent(self, state: AgentState) -> AgentState:
        #找到了可接续的诉求，就立即返回
        follow_up = self._classify_order_no_follow_up(state)
        if follow_up is not None:
            return follow_up
            
        fallback = self._classify_intent_by_rule(state)
        fallback["intent_classifier"] = "rule"
        
        message = state["user_message"]
        
        mentions_market = any(
            market in message
            for market in ("日本", "韩国", "美国", "欧盟", "英国", "澳洲", "澳大利亚", "加拿大")
        )
        mentions_package_damage = any(
            phrase in message
            for phrase in ("外包装", "包装破损", "包装损伤")
        ) and any(
            phrase in message
            for phrase in ("压痕", "破损", "损伤")
        )
        refers_to_own_order = any(
            phrase in message
            for phrase in ("我的订单", "这笔订单", "这单", "我的包裹", "这个包裹")
        )

        if (
            fallback["intent"] == "rag_qa"
            and mentions_market
            and mentions_package_damage
            and not refers_to_own_order
        ):
            return {
                **fallback,
                "intent_reason": "客户询问特定市场的包装损伤退款政策。",
            }
        
        mentions_ticket_topic = any(
            word in message.upper() for word in ("VIP", "投诉", "工单")
        )
        asks_priority = any(
            phrase in message
            for phrase in (
                "优先级是什么",
                "优先级应该是什么",
                "优先级怎么定",
                "优先级怎么划分",
                "怎么判断优先级",
            )
        )
        requests_ticket_action = any(
            phrase in message
            for phrase in (
                "帮我建工单",
                "帮我创建工单",
                "请创建工单",
                "我要建工单",
                "请转人工",
                "帮我转人工",
                "转人工客服",
            )
        )

        if mentions_ticket_topic and asks_priority and not requests_ticket_action:
            return {
                **fallback,
                "intent": "rag_qa",
                "intent_classifier": "rule",
                "intent_reason": "客户询问投诉或工单的优先级规则，转入知识库问答。",
            }
        
        asks_refund_timing = any(
            phrase in message
            for phrase in (
                "退款多久到账",
                "退款多久能到账",
                "退款什么时候到账",
                "退款什么时候能到账",
                "退款几天到账",
                "退款到账需要多久",
            )
        )
        asks_refund_eligibility = any(
            phrase in message
            for phrase in ("能退款吗", "能不能退款", "可以退款吗", "能否退款")
        )

        if (
            asks_refund_timing
            and not asks_refund_eligibility
            and fallback["intent"] != "ticket_create"
        ):
            return {
                **fallback,
                "intent": "rag_qa",
                "intent_classifier": "rule",
                "intent_reason": "客户询问退款到账时效，转入知识库问答。",
            }
        
        mentions_delivery = any(word in message for word in ("物流", "包裹", "轨迹"))
        describes_no_update = any(
            phrase in message
            for phrase in ("没更新", "未更新", "没有更新", "无更新", "停滞")
        )
        asks_how_to_handle = any(
            phrase in message for phrase in ("怎么办", "怎么处理", "如何处理")
        )

        if (
            fallback["order_no"]
            and fallback["intent"] != "ticket_create"
            and mentions_delivery
            and describes_no_update
            and asks_how_to_handle
        ):
            return {
                **fallback,
                "intent": "aftersales_check",
                "intent_classifier": "context" if state.get("memory_used") else "rule",
                "intent_reason": "识别到这笔订单物流未更新，客户询问如何处理。",
            }
        
        if state.get("memory_used") and fallback["intent"] in (
            "order_query", "aftersales_check"
        ):
            request_kind = (
                "售后诉求"
                if fallback["intent"] == "aftersales_check"
                else "查单诉求"
            )
            return {
                **fallback,
                "intent_classifier": "context",
                "intent_reason": f"沿用本会话最近的订单号，并识别到{request_kind}。",
            }
            
        if not settings.agent_intent_use_llm:
            return fallback
        
        try: # .bind(...) 返回一个带有预设调用参数的对象
            model = create_chat_model(temperature=0.0).bind(
                response_format={"type": "json_object"}
            )
            response = await model.ainvoke([
                ("system", INTENT_PROMPT),
                ("human", state["user_message"])
            ])
            payload = json.loads(response.content)
            if not isinstance(payload, dict):
                raise ValueError("Intent response must be an object")

            intent = payload.get("intent")
            reason = payload.get("reason")
            if intent not in ALLOWED_INTENTS:
                raise ValueError("Unexpected intent")
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError("Intent reason must be a non-empty string")
            reason = reason.strip()
        except Exception as exc:
            logger.warning("Intent classification fallback: %s", type(exc).__name__)
            return fallback
        
        if intent in ("order_query", "aftersales_check") and fallback["order_no"] is None:
            intent = "clarify"
            reason = "当前缺少订单号，请补充订单号后再处理。"
        #**fallback 把 fallback 里的键和值展开到新字典
        #字典里，同一个键后写的值会覆盖先写的值
        return {**fallback,"intent": intent, "intent_classifier": "llm", "intent_reason": reason,}
            
        
    #从用户原话里提取订单号，再判断这句话能不能直接进入订单查询。
    def _classify_intent_by_rule(self, state: AgentState) -> AgentState:
        message = state["user_message"]
        # match = ORDER_NO_PATTERN.search(message.upper()) #正则就在大写文本里找
        # order_no = match.group(0) if match else None #`match.group(0)` 取出完整命中的字符串
        order_no = state.get("order_no")

        intent = "clarify" # 默认意图
        if any(word in message for word in TICKET_KEYWORDS):
            intent = "ticket_create"
        elif order_no and any(word in message for word in AFTERSALES_KEYWORDS):
            intent = "aftersales_check"
        elif order_no and any(word in message for word in ORDER_KEYWORDS):
            intent = "order_query"
        elif order_no is None and any(word in message for word in POLICY_KEYWORDS):
            intent = "rag_qa"
        else:
            intent = "clarify"

        return {
            "intent": intent,
            "order_no": order_no,
            "intent_reason": RULE_INTENT_REASONS[intent],
        }

    #返回order表项和actions
    async def _query_order_with_action(
        self, order_no: str
    ) -> tuple[Order | None, dict]:
        order = await self.order_service.get_by_order_no(order_no)

        if order is None:
            return None, {
                "tool": "query_order",
                "status": "not_found",
                "summary": f"order not found: {order_no}",
                "metadata": {"order_no": order_no},
            }

        return order, {
            "tool": "query_order",
            "status": "success",
            "summary": f"found order {order_no}",
            "metadata": {
                "order_no": order_no,
                "logistics_status": order.logistics_status,
                "payment_status": order.payment_status,
            },
        }


    # Agent 里负责查订单的节点
    async def _order_node(self, state: AgentState) -> AgentState:
        order_no = state.get("order_no")
        if order_no is None:
            return await self._clarify_node(state)

        order, query_action = await self._query_order_with_action(order_no)
        if order is None:
            return {
                "order": None,
                "answer": f"没有查询到订单 {order_no}，请核对订单号。",
                "actions": [query_action],
            }

        order_data = OrderResponse.model_validate(order, from_attributes=True)
        return {
            "order": order_data.model_dump(
                mode="json", exclude={"id", "created_at"}
            ),
            "answer": (
                f"已查询到订单 {order.order_no}："
                f"支付状态为 {order.payment_status}，"
                f"履约状态为 {order.fulfillment_status}，"
                f"物流状态为 {order.logistics_status}。"
            ),
            "actions": [query_action],
        }
    """
    async def _order_node(self, state: AgentState) -> AgentState:
        order_no = state["order_no"]
        if order_no is None:
            return self.clarify_node(state)
        # 查到订单后，把机器要用的数据和用户要看的文字分别准备好。
        order = await self.order_service.get_by_order_no(order_no)
        if order is None:
            return {
                "order": None,
                "answer": f"没有查询到订单 {order_no}，请核对订单号。",
            }

        order_data = OrderResponse.model_validate(order, from_attributes=True)
        return { # model_dump() 把这个实例转成字典 exclude指定省略 id 和 created_at
            "order": order_data.model_dump(mode="json", exclude={"id", "created_at"}),
            "answer": (
                f"已查询到订单 {order.order_no}："
                f"支付状态为 {order.payment_status}，"
                f"履约状态为 {order.fulfillment_status}，"
                f"物流状态为 {order.logistics_status}。"
            ),
        }
    """
    
    #售后节点
    async def aftersales_node(self, state: AgentState) -> AgentState:
        return await self._run_with_log(
            "aftersales_node", state, self._aftersales_node
        )

    #售后节点
    async def _aftersales_node(self, state: AgentState) -> AgentState:
        order_no = state.get("order_no")
        if order_no is None:
            return {
                "aftersales_result": None,
                "answer": "请提供订单号，我可以帮您判断售后资格。",
            }

        order, query_action = await self._query_order_with_action(order_no)
        if order is None:
            return {
                "order": None,
                "aftersales_result": None,
                "answer": f"没有查询到订单 {order_no}，请核对订单号。",
                "actions": [query_action],
            }

        result = AftersalesRuleService().evaluate(order)
        actions = [query_action, {
            #检查售后资格
            "tool": "check_aftersales",
            "status": "success",
            "summary": (
                "checked aftersales eligibility, "
                f"requires_human_review={result['requires_human_review']}"
            ),
            "metadata": {
                "order_no": order_no,
                "refundable": result["refundable"],
                "exchangeable": result["exchangeable"],
                "resendable": result["resendable"],
                "requires_human_review": result["requires_human_review"],
            },
        }]
        reasons = "；".join(result["reasons"])
        answer = f"订单 {order_no} 的售后判断结果：{reasons}。"
        ticket_no = None
        #判断是否需要转人工
        if result["requires_human_review"]:
            request = CreateTicketRequest(
                user_id=order.user_id,
                order_no=order_no,
                session_id=state.get("session_id"),
                issue_type="resend" if result["resendable"] else "other",
                title=f"订单 {order_no} 需要人工审核",
                description=reasons,
                source="agent",
            )
            ticket, status = await self.ticket_service.get_or_create_open_ticket_with_status(request)
            actions.append(self._ticket_action(ticket, status))
            ticket_no = ticket.ticket_no
            answer += f" 已为您创建或关联工单 {ticket_no}，后续由人工处理。"

        order_data = OrderResponse.model_validate(order, from_attributes=True)
        return {
            "order": order_data.model_dump(mode="json", exclude={"id", "created_at"}),
            "aftersales_result": result,
            "ticket_no": ticket_no,
            "answer": answer,
            "actions": actions,
        }


    def _ticket_action(self, ticket: Ticket, status: str) -> dict:
        summary = (
            f"reused open ticket {ticket.ticket_no}" #复用工单
            if status == "reused"
            else f"created ticket {ticket.ticket_no}" #新建工单
        )
        return {
            "tool": "create_or_get_ticket",
            "status": status,
            "summary": summary,
            "metadata": {
                "ticket_no": ticket.ticket_no,
                "order_no": ticket.order_no,
                "issue_type": ticket.issue_type,
            },
        }


    def _rag_action(self, sources: list[dict], retrieval_mode: str) -> dict:
        source_count = len(sources)
        return {
            "tool": "rag_answer",
            "status": "success",
            "summary": f"generated RAG answer with {source_count} sources",
            "metadata": {
                "source_count": source_count,
                "retrieval_mode": retrieval_mode,
            },
        }

    """
    图里的某个节点还在运行时，可以主动发出一条字典，让外面的 graph.astream() 循环立刻读到
    """
    #流式rag政策回答节点
    async def _stream_rag_node(self, state: AgentState) -> AgentState:
        write = get_stream_writer() #第三方 LangGraph 的函数
        sources: list[dict] = []
        answer_parts: list[str] = []

        rag_service = RagService(self.db)
        async for event in rag_service.stream_answer(
            query=state["user_message"], top_k=5
        ):
            if event["type"] == "sources":
                sources = event["sources"]
                write({"type": "sources", "sources": sources}) #把这条字典送进图的 custom 事件流
            elif event["type"] == "token":
                content = event["content"]
                answer_parts.append(content)
                write({"type": "token", "content": content}) #把这条字典送进图的 custom 事件流

        return {
            "answer": "".join(answer_parts),
            "sources": sources,
            "actions": [self._rag_action(sources, "vector")],
        }

    async def rag_node(
        self, state: AgentState, config: RunnableConfig
    ) -> AgentState:
        handler = self._rag_node
        if config.get("configurable", {}).get("stream_rag"):
            handler = self._stream_rag_node

        return await self._run_with_log("rag_node", state, handler)
    
    async def _rag_node(self, state: AgentState) -> AgentState:
        result = await RagService(self.db).answer(
            query=state["user_message"], top_k=5
        )
        sources = result["sources"]
        return {
            "answer": result["answer"],
            "sources": sources,
            "actions": [
                self._rag_action(sources, result["retrieval_mode"])
            ],
        }
    
    
    
    #工单节点
    async def _ticket_node(self, state: AgentState) -> AgentState:
        request = CreateTicketRequest(
            user_id=state.get("user_id"),
            order_no=state.get("order_no"),
            session_id=state.get("session_id"),
            issue_type="other",
            title="用户请求人工客服介入",
            description=state["user_message"],
            priority="medium",
            source="agent",
        )
        ticket = await self.ticket_service.create_ticket(request)
        return {
            "ticket_no": ticket.ticket_no,
            "answer": f"已为您创建工单 {ticket.ticket_no}，人工客服会继续跟进处理。",
            "actions": [self._ticket_action(ticket, "created")],
        }
    
    #澄清节点
    async def _clarify_node(self, state: AgentState) -> AgentState:
        return {"order": None, "answer": "请提供订单号，并说明您要查询的订单状态。"}

    #把「执行一个 Agent 节点」和「记录这个节点怎么执行的」放到一个可复用的函数里
    #前面只给 response_guard_node() 写过节点日志。现在订单、售后、工单等节点如果也要留日志，就可以共用这套流程。
    async def _run_with_log(
        self,
        node_name: str,
        state: AgentState,
        handler: Callable[[AgentState], Awaitable[AgentState]],
    ) -> AgentState:
        input_json = json.dumps(state, ensure_ascii=False, default=str)
        started_at = perf_counter()

        try:
            updates = await handler(state)
        except Exception as exc:
            duration_ms = int((perf_counter() - started_at) * 1000)
            try:
                async with AsyncSessionLocal() as log_db:
                    log_db.add(AgentNodeLog(
                        trace_id=get_trace_id(),
                        session_id=state.get("session_id"),
                        node_name=node_name,
                        intent=state.get("intent"),
                        input_json=input_json,
                        output_json=None,
                        duration_ms=duration_ms,
                        status="failed",
                        error_message=str(exc),
                    ))
                    await log_db.commit()
            except Exception as log_error:
                exc.add_note(f"Failed to save {node_name} log: {log_error}")
            raise

        duration_ms = int((perf_counter() - started_at) * 1000)
        self.db.add(AgentNodeLog(
            trace_id=get_trace_id(),
            session_id=state.get("session_id"),
            node_name=node_name,
            intent=state.get("intent"),
            input_json=input_json,
            output_json=json.dumps(updates, ensure_ascii=False, default=str),
            duration_ms=duration_ms,
            status="success",
        ))
        return updates

    async def response_guard_node(self, state: AgentState) -> AgentState:
        return await self._run_with_log(
            "response_guard_node", state, self._response_guard_node
        )

    """
    #回答审查节点
    #给已有的回复审查加了节点日志
    #外面这层记录审查前收到了什么、审查后改了什么、这一步用了多久，然后把审查结果交回给图
    async def response_guard_node(self, state: AgentState) -> AgentState:
        #执行前留下一份快照
        input_json = json.dumps(state, ensure_ascii=False, default=str) #返回 JSON 字符串

        started_at = perf_counter() #调用 perf_counter() 得到一个可用于计时的秒数
        try:
            updates = await self._response_guard_node(state)
        except Exception as exc:#外层的 exc 是审查原本的错误，比如模型超时
            duration_ms = int((perf_counter() - started_at) * 1000)
            try:#新开 log_db，是为了让节点日志和业务操作各用自己的事务
                async with AsyncSessionLocal() as log_db:
                    log_db.add(AgentNodeLog(
                        trace_id=get_trace_id(),
                        session_id=state.get("session_id"),
                        node_name="response_guard_node",
                        intent=state.get("intent"),
                        input_json=input_json,
                        output_json=None,
                        duration_ms=duration_ms,
                        status="failed",
                        error_message=str(exc),
                    ))#节点日志已经单独提交。后续 self.db.rollback() 只回滚业务会话里的未提交操作，这条日志仍能查到。
                    await log_db.commit()
            except Exception as log_error:#内层的 log_error 是保存日志时又发生的错误
                exc.add_note(f"Failed to save response guard log: {log_error}")
            raise
        duration_ms = int((perf_counter() - started_at) * 1000)

        log = AgentNodeLog(
            trace_id=get_trace_id(),
            session_id=state.get("session_id"),
            node_name="response_guard_node",
            intent=state.get("intent"),
            input_json=input_json,
            output_json=json.dumps(updates, ensure_ascii=False, default=str),
            duration_ms=duration_ms,
            status="success",
        )
        self.db.add(log)
        return updates
    """


    #回答审查节点
    async def _response_guard_node(self, state: AgentState) -> AgentState:
        answer = state.get("answer")
        if not answer:
            return {
                "guard_checked": False,
                "guard_safe": None,
                "guard_reason": "answer is empty",
                "original_answer": None,
            }

        result = await ResponseGuard().check(
            user_message=state["user_message"],
            answer=answer,
            intent=state.get("intent"),
        )

        updates: AgentState = {
            "guard_checked": True,
            "guard_safe": result["safe"],
            "guard_reason": result.get("reason"),
            "original_answer": None,
        }

        rewritten_answer = result.get("rewritten_answer")
        if not result["safe"] and rewritten_answer:
            updates["original_answer"] = answer
            updates["answer"] = rewritten_answer

        return updates
        
    async def build_context_node(self, state: AgentState) -> AgentState:
        return await self._run_with_log(
            "build_context", state, self._build_context_node
        )

    async def classify_intent(self, state: AgentState) -> AgentState:
        return await self._run_with_log(
            "classify_intent", state, self._classify_intent
        )

    async def order_node(self, state: AgentState) -> AgentState:
        return await self._run_with_log("order_node", state, self._order_node)
        
    """
    async def rag_node(self, state: AgentState) -> AgentState:
        return await self._run_with_log("rag_node", state, self._rag_node)
    """
    
    async def ticket_node(self, state: AgentState) -> AgentState:
        return await self._run_with_log("ticket_node", state, self._ticket_node)

    async def clarify_node(self, state: AgentState) -> AgentState:
        return await self._run_with_log("clarify_node", state, self._clarify_node)