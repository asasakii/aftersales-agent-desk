"""	节点之间传递的数据，比如用户问题、订单号、意图和售后判断结果。"""
from typing import TypedDict

from app.services.fulfillment_availability_service import FulfillmentAvailabilityService


# 保存图运行期间可访问的服务对象，供节点从 Runtime 中读取。
class AgentContext(TypedDict, total=False):
    # 身份和申请键只属于当前 HTTP 请求，绝不从历史检查点恢复。
    support_user: str
    review_key: str | None
    fulfillment_service: FulfillmentAvailabilityService


# 保存经过售后校验的补发参数，由履约节点用来限定工具调用。
class ResendInventoryRequest(TypedDict):
    order_no: str
    sku: str | None
    line_id: str | None
    quantity: int

#total=False 表示这些键可以暂时缺席
class AgentState(TypedDict, total=False):
    review: dict | None
    tool_stop: str | None
    user_message: str
    intent: str
    order_no: str | None
    order: dict[str, object] | None
    answer: str
    
    guard_checked: bool # 审查与否
    guard_safe: bool | None # 原草稿有没有通过审查
    guard_reason: str | None # 审查理由
    original_answer: str | None # 改写前的客服草稿
    
    aftersales_result: dict[str, object] | None
    resend_inventory_request: ResendInventoryRequest | None
    aftersales_ticket_request: dict[str, object] | None
    session_id: str | None # 客服会话编号
    ticket_no: str | None # 关联的售后工单编号
    sources: list[dict[str, object]] # 问答引用的政策切片列表
    user_id: str | None # 发消息的用户的编号
    intent_classifier: str # 记录意图识别走的是llm还是rule
    recent_order_no: str | None
    memory_used: bool # 这一次要不要借用上次的订单号
    recent_messages: list[dict]
    actions: list[dict] # 是否查了订单，以及查到了没有
    intent_reason: str
    is_follow_up: bool # 是否像追问
    #memory_reason 区分同一个订单号是从检查点读到的，还是从聊天记录找回的。
    memory_reason: str | None # 编号是从哪里找回来的
