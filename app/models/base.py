#用来定义数据库模型的基类，提供登记机制
from sqlalchemy.orm import DeclarativeBase
from datetime import datetime
from sqlalchemy import DateTime,func #用来在 Python 代码里表示数据库函数 比如 func.now() 表示 MySQL 的 NOW()，也就是「取数据库当前的时间」。
from sqlalchemy.orm import Mapped,mapped_column
class Base(DeclarativeBase):#基类提供登记机制
    pass

#Mixin 可以理解为一组可借用的能力：订单表要记录创建和更新时间，后面的其他表也可能需要。
class TimestampMixin:
    created_at:Mapped[datetime] = mapped_column(DateTime,server_default=func.now())
    updated_at:Mapped[datetime] = mapped_column(DateTime,server_default=func.now(), onupdate=func.now()) #sqlalchemy发出更新但没指定更新时间时取当前时间


