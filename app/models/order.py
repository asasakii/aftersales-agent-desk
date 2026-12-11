from datetime import datetime # datetime 类。这个类表示一个具体的日期和时间
from decimal import Decimal

from app.models.base import Base,TimestampMixin
from sqlalchemy import String, Numeric, DateTime # 均描述数据库的类型
from sqlalchemy.orm import Mapped,mapped_column # Mapped 标注 Python 属性的类型，这个属性由 SQLAlchemy 管理
                                                # mapped_column 声明数据库列的规则。

class Order(Base,TimestampMixin):
    __tablename__ = "orders" #tablename` 是 SQLAlchemy 约定的属性名，它靠这个名字找到你填写的表名。
    id:Mapped[int] = mapped_column(primary_key=True,autoincrement=True) #主键，自动分配
    order_no:Mapped[str] = mapped_column(String(64),index=True,nullable=False,unique=True)
    #索引，订单号按序排列，方便通过订单号“二分”查找
    #具体实现上，MySQL 的 InnoDB 通常用 B+ 树来组织这种索引

    #nullable=False表示数据库要求每条订单都为这一列提供值
    user_id:Mapped[str] = mapped_column(String(64),index=True,nullable=False)
    platform:Mapped[str] = mapped_column(String(32),nullable=False)
    country:Mapped[str] = mapped_column(String(32),nullable=False)

    #币种，现金量
    #`Numeric(10, 2)` 描述 数据库怎样存储这一列。`10` 是总位数，包含小数部分。`2` 是小数位数
    currency:Mapped[str] = mapped_column(String(16),nullable=False)
    total_amount:Mapped[Decimal] = mapped_column(Numeric(10,2),nullable=False)

    #支付，履约，物流状态
    payment_status:Mapped[str] = mapped_column(String(32),nullable=False)
    fulfillment_status:Mapped[str] = mapped_column(String(32),nullable=False)
    logistics_status:Mapped[str] = mapped_column(String(32),nullable=False)
    #发货时间，签收时间
    shipped_at:Mapped[datetime|None] = mapped_column(DateTime,nullable=True)
    delivered_at:Mapped[datetime|None] = mapped_column(DateTime,nullable=True)
    #基类Mixin记录何时写入，何时更新

