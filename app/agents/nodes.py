"""	做一步工作的函数，比如查询订单、判断售后资格、创建工单。"""
import re #`re.compile(r"ORDER\d+")` 会创建一个可重复使用的正则对象
from functools import partial

from app.agents.fulfillment_input import (
    LINE_ID_PATTERN,
    NEGATED_RESEND_PATTERN,
    SKU_PATTERN,
    parse_resend_request,
)
from app.agents.fulfillment_model import (
    RESEND_INVENTORY_TOOL_NAME,
    answer_from_resend_tool,
    classify_resend_intent,
    request_resend_tool,
)
from langgraph.runtime import Runtime
from app.services.support_service import Ask, handle
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.state import AgentContext, AgentState, ResendInventoryRequest
from app.schemas.order import OrderResponse
from app.services.order_service import OrderService

from app.services.aftersales_rule_service import AftersalesRuleService
from app.services.fulfillment_availability_service import FulfillmentAvailabilityService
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
# 将库存核实状态映射成客服措辞，清楚区分缺货、结果未知及待人工审核。
RESEND_AVAILABILITY_REPLIES = {
    "needs_clarification": "请提供要补发的一个 SKU 或订单行编号，以及明确的补发件数。",
    "invalid_quantity": "请提供大于零的补发件数。",
    "order_items_unavailable": "暂时无法确认这笔订单的商品明细。",
    "oms_unavailable": "订单明细暂时无法查询。",
    "item_not_found": "这笔订单里找不到对应商品，请核对 SKU 或订单行编号。",
    "quantity_exceeds_order": "申请数量超过这条订单行的原购买数量，请核对件数。",
    "inventory_unknown": "暂时查不到该商品在指定仓库的库存记录。",
    "inventory_unavailable": "库存系统暂时无法查询，当前可用量有待确认。",
    "available": "当前仓库有足够的可用库存，补发仍需人工审核。",
    "insufficient_stock": "当前仓库的可用库存不足以满足申请数量。",
}

class AgentNodes:
    # 为查单和人工工单保留本轮请求的数据库会话。
    def __init__(self, db: AsyncSession) -> None:
        self.order_service = OrderService(db)
        self.ticket_service = TicketService(db)
        self.db = db
        
    # 判断整条消息是否只是在补充订单号，供多轮追问和订单号提取复用。
    def _order_no_only(self, text: str) -> str | None:
        # 先识别商品字段，避免去除空格后把「SKU USB-2」拼成一个订单号。
        if SKU_PATTERN.search(text) or LINE_ID_PATTERN.search(text):
            return None

        # 沿用原来的格式处理，兼容裸订单号及「订单号」「ORDER_NO」前缀。
        normalized = re.sub(r"\s+", "", text.upper())
        normalized = re.sub(r"^(?:订单号|ORDER_NO)[:：]?", "", normalized, count=1)

        # 只有整条处理后的文本都符合原订单号规则，才视为单独补充订单号。
        match = ORDER_NO_PATTERN.fullmatch(normalized)
        return match.group(0) if match else None

    # 从单独的订单号或包含业务诉求的句子里提取订单号。
    def _extract_order_no(self, text: str) -> str | None:
        # 优先处理客户只发订单号的情况。
        order_no = self._order_no_only(text)
        if order_no is not None:
            return order_no

        # 只在查找用的副本里遮掉商品标识，用空格保留相邻文本的边界。
        order_text = SKU_PATTERN.sub(" ", text)
        order_text = LINE_ID_PATTERN.sub(" ", order_text)

        # 沿用已有订单号格式，在剩余文本里查找可用订单号。
        match = ORDER_NO_PATTERN.search(order_text.upper())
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
            "review": None,
            "tool_stop": None,
            # 查询和工单草稿只对本轮有效，避免沿用检查点中的旧任务。
            "resend_inventory_request": None,
            "aftersales_ticket_request": None,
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
    
    # 执行售后资格和补发意图判断，结果交给图的条件路由。
    async def aftersales_node(
        self, state: AgentState, runtime: Runtime[AgentContext]
    ) -> AgentState:
        service = (runtime.context or {}).get("fulfillment_service")
        handler = partial(self._aftersales_node, fulfillment_enabled=service is not None)
        return await self._run_with_log("aftersales_node", state, handler)

    # 先按原规则核对订单，再由模型判断本轮是否明确提出补发。
    async def _aftersales_node(
        self, state: AgentState, *, fulfillment_enabled: bool = False
    ) -> AgentState:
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
        # 模型负责判断诉求。后端只使用从客户原话中提取到的完整参数。
        resend_request: ResendInventoryRequest | None = None
        if fulfillment_enabled and result["resendable"]:
            message = state["user_message"]
            wants_resend = await classify_resend_intent(message)
            if wants_resend and not NEGATED_RESEND_PATTERN.search(message):
                parsed = parse_resend_request(message)
                if parsed is None or parsed.needs_clarification or parsed.quantity is None:
                    answer += f" {RESEND_AVAILABILITY_REPLIES['needs_clarification']}"
                else:
                    resend_request = {
                        "order_no": order_no,
                        "sku": parsed.sku,
                        "line_id": parsed.line_id,
                        "quantity": parsed.quantity,
                    }

        # 人工审核由原规则决定，先保存一份工单草稿供收尾节点提交。
        ticket_request = None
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
            ticket_request = request.model_dump(mode="json")

        order_data = OrderResponse.model_validate(order, from_attributes=True)
        return {
            "order": order_data.model_dump(mode="json", exclude={"id", "created_at"}),
            "aftersales_result": result,
            "ticket_no": None,
            "resend_inventory_request": resend_request,
            "aftersales_ticket_request": ticket_request,
            "answer": answer,
            "actions": actions,
        }


    # 在独立履约节点中让模型发出只读工具请求。
    async def fulfillment_availability_node(
        self, state: AgentState, runtime: Runtime[AgentContext]
    ) -> AgentState:
        service = (runtime.context or {}).get("fulfillment_service")
        handler = partial(self._check_resend_availability, service=service)
        return await self._run_with_log("fulfillment_availability_node", state, handler)

    # 确认模型的工具请求与本轮订单一致后，执行已登记的只读工具。
    async def _check_resend_availability(
        self,
        state: AgentState,
        *,
        service: FulfillmentAvailabilityService | None,
    ) -> AgentState:
        request = state.get("resend_inventory_request")
        if request is None or service is None:
            return {"resend_inventory_request": None}

        order_no = request["order_no"]
        tool_call = await request_resend_tool(order_no)
        if tool_call is None:
            return {
                "answer": f"{state['answer']} 暂时无法核实补发库存。",
                "resend_inventory_request": None,
            }

        # 数量、SKU、订单行和仓库范围由后端决定，模型只触发本轮已允许的查询。
        availability = await service.check(
            order_no=order_no,
            quantity=request["quantity"],
            sku=request["sku"],
            line_id=request["line_id"],
        )

        # 工具调用日志在实际执行后追加，并保留本轮已校验的订单号。
        actions = list(state.get("actions") or [])
        actions.append({
            "tool": RESEND_INVENTORY_TOOL_NAME,
            "status": availability.status,
            "summary": "checked resend inventory availability",
            "metadata": {
                "order_no": order_no,
                "tool_call_id": tool_call.tool_calls[0]["id"],
            },
        })

        # 将真实工具结果作为 ToolMessage 交回模型，再把核实结论追加到回复。
        approved_reply = RESEND_AVAILABILITY_REPLIES[availability.status]
        reply = await answer_from_resend_tool(
            order_no, tool_call, availability.status, approved_reply
        )
        return {
            "answer": f"{state['answer']} {reply}",
            "actions": actions,
            "resend_inventory_request": None,
        }

    # 汇合库存核实和跳过库存两条路径，并记录工单收尾节点日志。
    async def complete_aftersales_node(self, state: AgentState) -> AgentState:
        return await self._run_with_log(
            "complete_aftersales_node", state, self._complete_aftersales_node
        )

    # 依据原售后规则的草稿创建或复用人工工单。
    async def _complete_aftersales_node(self, state: AgentState) -> AgentState:
        ticket_request = state.get("aftersales_ticket_request")
        if ticket_request is None:
            return {}

        request = CreateTicketRequest.model_validate(ticket_request)
        ticket, status = await self.ticket_service.get_or_create_open_ticket_with_status(
            request
        )
        actions = list(state.get("actions") or [])
        actions.append(self._ticket_action(ticket, status))
        return {
            "ticket_no": ticket.ticket_no,
            "answer": (
                f"{state['answer']} 已为您创建或关联工单 {ticket.ticket_no}，"
                "后续由人工处理。"
            ),
            "actions": actions,
            "aftersales_ticket_request": None,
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

    # 受控会话先做确定性分流。带订单的请求统一经过归属检查，禁止进入旧的自动建单路径。
    async def classify_intent(self, state: AgentState, runtime: Runtime[AgentContext]) -> AgentState:
        context = runtime.context or {}
        if not context.get("support_user"):
            return await self._run_with_log("classify_intent", state, self._classify_intent)

        # 无订单的通用政策继续复用原有 RAG，保留其生成回答与流式引用。
        async def route(current):
            choice = self._classify_intent_by_rule(current)
            if (not current.get("order_no") and context.get("review_key") is None
                    and not parse_resend_request(current["user_message"])
                    and choice["intent"] == "rag_qa"):
                return {**choice, "intent_classifier": "rule"}
            return {"intent": "support", "order_no": current.get("order_no"),
                    "intent_classifier": "rule", "intent_reason": "由受控客服工具核实。"}

        return await self._run_with_log("classify_intent", state, route)

    # 工具循环只接收本轮已认证的身份。保留父图的消息、检查点和节点日志格式。
    async def support_node(self, state: AgentState, runtime: Runtime[AgentContext]) -> AgentState:
        context = runtime.context

        # 内部模型消息留在子图，父图只保存确定的事实摘要和审批结果。
        async def run(current):
            body = Ask(question=current["user_message"], order_no=current.get("order_no"),
                       review_key=context.get("review_key"))
            result = await handle(body, context.get("fulfillment_service"),
                                  ("customer", context["support_user"]))
            review = result.get("review")
            return {
                "answer": result["answer"], "sources": result["sources"],
                "actions": [{"tool": name, "status": "success", "summary": "已取得工具结果"}
                            for name in result["actions"]],
                "review": review, "tool_stop": result["stop"],
                "ticket_no": review.get("ticket_no") if review else None,
                "aftersales_result": {"requires_human_review": bool(review and review["status"] == "pending")},
            }

        return await self._run_with_log("support_node", state, run)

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
