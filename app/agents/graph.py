"""决定下一步去哪。比如缺少订单号时，下一步走到询问用户的节点。"""
from langgraph.constants import END, START
from langgraph.graph import StateGraph #图构建类，`StateGraph(AgentState)` 创建构建器
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.nodes import AgentNodes
from app.agents.state import AgentContext, AgentState
from langgraph.checkpoint.base import BaseCheckpointSaver
#检查点基类，这里用来标注 checkpointer 参数

from collections.abc import AsyncIterator
#AsyncIterator[dict] 表示可以用 async for 逐条取出字典
from langchain_core.runnables import RunnableConfig
#配置类型。例如 {"configurable": {"thread_id": "12"}} 可以指定图运行时使用哪份会话检查点。
from langgraph.graph.state import CompiledStateGraph
#LangGraph 的类，这里用来标注已编译的图

#读取上一个节点写下的 intent，把它作为分支名交给 LangGraph
def route_by_intent(state: AgentState) -> str:
    return state.get("intent", "clarify")
    # clarify写在 .get() 的第二个参数位置，作用是提供一个默认值

# 已获得合格的补发请求时才进入独立履约节点。
def route_after_aftersales(state: AgentState) -> str:
    if state.get("resend_inventory_request") is not None:
        return "fulfillment_availability_node"
    return "complete_aftersales_node"


#三个节点连成一条可运行的流程。 入口先判断用户意图，再根据意图去查订单或请用户补充信息。
def build_agent_graph(
    db: AsyncSession,
    *,
    checkpointer: BaseCheckpointSaver | None = None,
):
    nodes = AgentNodes(db)
    # 应用依赖通过运行上下文进入节点，业务状态仍单独写入检查点。
    workflow = StateGraph(AgentState, context_schema=AgentContext)
    
    workflow.add_node("build_context", nodes.build_context_node)
    workflow.add_node("classify_intent", nodes.classify_intent)
    # 受控工具循环与原有业务节点共用同一个会话入口。
    workflow.add_node("support_node", nodes.support_node)
    workflow.add_node("order_node", nodes.order_node)
    workflow.add_node("clarify_node", nodes.clarify_node)
    workflow.add_node("aftersales_node", nodes.aftersales_node)
    workflow.add_node("fulfillment_availability_node", nodes.fulfillment_availability_node)
    workflow.add_node("complete_aftersales_node", nodes.complete_aftersales_node)
    workflow.add_node("rag_node", nodes.rag_node)
    workflow.add_node("ticket_node", nodes.ticket_node)
    workflow.add_node("response_guard_node", nodes.response_guard_node)
    
    #workflow.add_edge(START, "classify_intent")
    workflow.add_edge(START, "build_context")
    workflow.add_edge("build_context", "classify_intent")
    workflow.add_conditional_edges(
        "classify_intent",
        route_by_intent, # 函数判断分支，返回值是"intent"的具体内容
        #根据"intent"的具体内容决定接下来去哪个节点
        {
        "support": "support_node",
        "order_query": "order_node",
        "aftersales_check": "aftersales_node", 
        "clarify": "clarify_node",
        "rag_qa": "rag_node",
        "ticket_create": "ticket_node",
        },
    )
    # 已由后端组装的库存和审批结论不能再交给模型自由改写。
    workflow.add_edge("support_node", END)
    workflow.add_edge("ticket_node", "response_guard_node")
    workflow.add_conditional_edges(
        "aftersales_node",
        route_after_aftersales,
        {
            "fulfillment_availability_node": "fulfillment_availability_node",
            "complete_aftersales_node": "complete_aftersales_node",
        },
    )
    # 两条售后路径共用原有的人工工单处理方式。
    workflow.add_edge("fulfillment_availability_node", "complete_aftersales_node")
    workflow.add_edge("complete_aftersales_node", "response_guard_node")
    workflow.add_edge("rag_node", "response_guard_node")
    workflow.add_edge("order_node", "response_guard_node")
    workflow.add_edge("clarify_node", "response_guard_node")
    workflow.add_edge("response_guard_node", END)
    return workflow.compile(checkpointer=checkpointer)
    #return workflow.compile() #组装成一张可以运行的 LangGraph 图
"""
调用，按图的流程执行后返回包含订单信息和回复的状态
graph = build_agent_graph(db)

result = await graph.ainvoke({
    "user_message": "帮我查 ORDER1001 的物流",
})
"""


#一边运行 Agent 图，一边把执行进度交给外层代码
async def stream_agent_graph(
    graph: CompiledStateGraph,
    state: AgentState,
    config: RunnableConfig | None = None,
    *,
    context: AgentContext | None = None,
) -> AsyncIterator[dict]:
    latest_state = state
    stream_config = dict(config or {})
    stream_config["configurable"] = {
        **stream_config.get("configurable", {}),
        "stream_rag": True,
    }

    """
    write({"type": "sources", "sources": sources}) #把这条字典送进图的 custom 事件流
    图里的某个节点还在运行时，可以主动发出一条字典，让外面的 graph.astream() 循环立刻读到
    """
    #可以把 "updates" 读成「这一步改了什么？」，把 "values" 读成「到这一步为止，状态里有什么？」。
    async for mode,data in graph.astream(
        state,
        config=stream_config,
        context=context,
        stream_mode=["updates", "values", "custom"], 
        #LangGraph 预先定义的流式模式名
    ):
        if mode =="custom":
            yield data
        elif mode == "values":
            latest_state = data
        elif mode == "updates" and "classify_intent" in data:
            classification = data["classify_intent"]
            yield{ #意图分类一完成，它就能先交出一条 intent 事件
                "type": "intent",
                "intent": classification["intent"],
                "order_no": classification.get("order_no"),
                "reason": classification.get("intent_reason"),
                "classifier": classification.get("intent_classifier"),
                }
    yield {"type": "result", "state": latest_state}









