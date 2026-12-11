from pydantic import BaseModel
#这个类把类型标注校验数据转为json

from decimal import Decimal

from datetime import datetime

#这次冒号后直接写 Python 类型，因为 Pydantic 读的是数据类型，数据库列的规则已经由 Order 负责。
class OrderResponse(BaseModel):
    id:int
    order_no:str
    user_id:str
    platform:str
    country:str
    currency:str
    total_amount:Decimal
    payment_status:str
    fulfillment_status:str
    logistics_status:str
    shipped_at:datetime|None
    delivered_at:datetime|None #None允许字段为空
    created_at:datetime
