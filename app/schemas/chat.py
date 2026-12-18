from pydantic import BaseModel, Field
#BaseModel定义 HTTP 接口收发的数据
from datetime import datetime
from app.schemas.knowledge import RagSource

#请求模型类 SendMessageRequest(session_id="CHAT-DEMO-001", content="你好") 表示向已有会话发消息
class SendMessageRequest(BaseModel):
    session_id: str
    # 只有用户明确提交申请时才提供 UUID。网络重试必须使用同一值。
    review_key: str | None = Field(default=None, max_length=36)
    content: str = Field(min_length=1)
    #`Field(min_length=1)` 要求文本至少有一个字符。收到空字符串时，FastAPI 在调用路由函数之前返回 422
    

#创建会话请求的模型
class CreateChatSessionRequest(BaseModel):
    user_id: str | None = Field(default=None, description="用户 ID")
    channel: str = Field(default="web", description="会话渠道")
    
    
#按声明的字段构造响应对象
class ChatSessionResponse(BaseModel):
    id: int
    session_id: str
    user_id: str | None
    channel: str
    status: str
    create_at: datetime
    

#描述 Agent 在这次问答中执行的一项操作
class AgentActionResponse(BaseModel):
    tool: str
    status: str
    summary: str
    metadata: dict = Field(default_factory=dict)


#描述整次问答的结果
class ChatMessageResponse(BaseModel):
    session_id: str
    user_message_id: int
    assistant_message_id: int
    assistant_content: str
    intent: str | None = None
    intent_reason: str | None = None
    intent_classifier: str | None = None
    order_no: str | None = None
    ticket_no: str | None = None
    review: dict | None = None
    tool_stop: str | None = None
    requires_human_review: bool = False
    sources: list[RagSource] = Field(default_factory=list)
    actions: list[AgentActionResponse] = Field(default_factory=list)
