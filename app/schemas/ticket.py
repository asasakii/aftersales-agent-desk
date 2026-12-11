from pydantic import BaseModel,Field
"""title: str = Field(min_length=1, max_length=255) 要求标题是长度为 1 到 255 的字符串"""
from datetime import datetime

"""`CreateTicketRequest` 校验客户端提供的资料"""
class CreateTicketRequest(BaseModel):
    user_id: str|None=None
    order_no: str|None=None
    session_id: str|None=None
    issue_type: str = Field(description="refund/exchange/resend/logistics/product/other")
    """问题类型。这里的 description 给接口文档提供说明，字段按 str 校验。"""
    title: str = Field(min_length=1,max_length=255)
    description: str = Field(min_length=1)
    priority: str = "medium"
    source: str="api"

"""工单接口的响应模型"""
class TicketResponse(BaseModel):
    created_at: datetime
    id: int
    ticket_no: str
    issue_type:str
    title: str
    description: str
    priority: str
    status: str
    source: str
    user_id: str|None
    order_no: str|None #工单关联的订单号。它可以是 None，因为客服有时需要先登记问题，等客户提供订单号后再关联订单。
    session_id: str|None #客服对话编号
    trace_id: str|None
    created_at: datetime

#定义工单列表单项
class TicketListItem(BaseModel):
    ticket_no: str
    order_no: str | None
    title: str
    priority: str
    status: str
    created_at: datetime


"""
更新工单状态接口的请求体模型
PATCH 是一种 HTTP 请求方法，用来局部修改已有的资源。在本项目里，它用于修改一张工单的状态。
"""
class UpdateTicketStatusRequest(BaseModel):
    status: str = Field(description="open/in_progress/resolved/closed")
    operator_id: str | None = Field(default=None,description="操作人ID")
    remark: str | None = Field(default=None,description="备注")

    
"""工单单条日志的响应模型"""
class TicketLogResponse(BaseModel):
    #字段名：类型
    id: int
    ticket_no: str
    action: str
    from_status: str | None
    to_status: str | None
    operator_id: str | None
    remark: str | None
    trace_id: str | None
    created_at: datetime
    
    
    
    