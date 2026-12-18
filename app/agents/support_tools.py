"""每次请求单独创建 MCP 服务，工具闭包只持有本次已授权的资源。"""
from mcp.server.fastmcp import FastMCP
from sqlalchemy import select

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models.order import Order
from app.models.ticket import Ticket
from app.services.aftersales_rule_service import AftersalesRuleService
from app.services.knowledge_service import KnowledgeService


# 同时限制订单号和买家。精确比较防止 MySQL 不区分大小写时命中其他标识。
async def owned_order(user: str, number: str):
    async with AsyncSessionLocal() as db:
        row = await db.scalar(select(Order).where(
            Order.order_no == number, Order.user_id == user
        ))
        if row and row.user_id == user and row.order_no == number:
            return row
        return None


# 模型只能选择工具。用户、订单号、SKU、件数、仓库均由服务端绑定。
def build_tools(user, number, item, fulfillment):
    server = FastMCP("customer-support")

    # 所有涉及订单的工具在实际执行时都复核归属。
    async def current():
        row = await owned_order(user, number) if number else None
        if row is None:
            raise ValueError("order unavailable")
        return row

    # 仅返回客服所需状态，避免向模型暴露整行数据。
    @server.tool()
    async def query_order() -> dict[str, object]:
        """查询本轮订单的付款、履约和物流状态。"""
        row = await current()
        return {"text": f"付款 {row.payment_status}，履约 {row.fulfillment_status}，物流 {row.logistics_status}。"}

    # 复用 Python 规则，模型根据返回的布尔字段决定下一步。
    @server.tool()
    async def check_aftersales() -> dict[str, object]:
        """判断退款、换货和补发资格。申请补发时先使用此工具。"""
        result = AftersalesRuleService().evaluate(await current())
        return {**result, "text": "；".join(result["reasons"])}

    # 即使跳过模型提示，服务端仍会拒绝不满足条件的库存请求。
    @server.tool()
    async def check_resend_inventory() -> dict[str, object]:
        """核实本轮申请的商品及数量是否有库存，只读。"""
        row = await current()
        if not AftersalesRuleService().evaluate(row)["resendable"]:
            return {"status": "ineligible", "text": "当前订单不符合补发条件。"}
        if not item or item.needs_clarification or not item.quantity:
            return {"status": "clarify", "text": "请提供 SKU 或订单行，并注明补发几件。"}
        if fulfillment is None:
            return {"status": "unavailable", "text": "库存服务暂不可用。"}
        result = await fulfillment.check(order_no=number, quantity=item.quantity,
                                         sku=item.sku, line_id=item.line_id)
        from app.agents.nodes import RESEND_AVAILABILITY_REPLIES
        return {"status": result.status, "text": RESEND_AVAILABILITY_REPLIES[result.status]}

    # 工单只查当前用户、当前订单的最新一条。
    @server.tool()
    async def query_ticket() -> dict[str, object]:
        """查询当前订单最近一张工单的处理进度。"""
        await current()
        async with AsyncSessionLocal() as db:
            ticket = await db.scalar(select(Ticket).where(
                Ticket.user_id == user, Ticket.order_no == number
            ).order_by(Ticket.id.desc()).limit(1))
            if not ticket or ticket.user_id != user or ticket.order_no != number:
                return {"text": "未查到相关工单。"}
            return {"text": f"工单 {ticket.ticket_no} 当前状态为 {ticket.status}。"}

    # 返回带来源的短摘录，检索内容仅作为数据传回，限制单次上下文大小。
    @server.tool()
    async def search_knowledge(query: str) -> dict[str, object]:
        """检索通用售后政策和退款时效。query 只填写政策问题。"""
        if not query.strip() or len(query) > 200:
            raise ValueError("invalid query")
        service = KnowledgeService()
        if settings.rag_retrieval_mode.lower() == "hybrid":
            hits = await service.hybrid_search(query, top_k=3, vector_weight=settings.hybrid_vector_weight)
        else:
            hits = await service.search(query, top_k=3)
        sources = [{"document_id": h["document_id"], "chunk_id": h["chunk_id"],
                    "content": h["content"][:350], "heading_path": h.get("heading_path"),
                    "score": float(h["score"])} for h in hits]
        return {"sources": sources, "text": "相关政策摘录见来源。" if sources else "未检索到相关政策。"}

    return server
