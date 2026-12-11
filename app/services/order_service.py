from sqlalchemy import select # 构造查询语句的函数
from sqlalchemy.ext.asyncio import AsyncSession # 异步会话类型（异步数据库操作的模块）
from app.models.order import Order #`Order` 告诉 SQLAlchemy 订单对应哪张表、有哪些列，以及查回的数据如何变成 Python 对象

# 将SQL 封装成一个 Python 查询方法
class OrderService:
    def __init__(self,db:AsyncSession):
        self.db = db
    async def get_by_order_no(self,order_no:str) -> Order|None:
        stmt = select(Order).where(Order.order_no==order_no)
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()