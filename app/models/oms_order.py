from datetime import datetime
from uuid import UUID

from sqlalchemy import Index, Uuid
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy import CheckConstraint, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.models.base import TimestampMixin


# 为 OMS 单独登记数据库表，供 OMS 的 Alembic 迁移使用。
class OmsBase(DeclarativeBase):
    pass


# 保存 OMS 订单头。一个订单头可以关联多条商品行。
class OmsOrder(OmsBase, TimestampMixin):
    __tablename__ = "oms_orders"

    # id 是数据库内部主键，order_no 是 HTTP 接口用来查单的业务编号。
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    order_no: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)

    # 保存订单所属用户，为后续核验订单归属提供依据。
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)

    # 服务层需要商品行时显式加载，避免异步代码访问属性时隐式发 SQL。
    items: Mapped[list["OmsOrderItem"]] = relationship(
        back_populates="order",
        lazy="raise",
    )


# 保存原订单的一条商品行，供售后核对 SKU 和原购买件数。
class OmsOrderItem(OmsBase, TimestampMixin):
    __tablename__ = "oms_order_items"
    __table_args__ = (
        # 行号在同一笔订单内唯一。同一个 SKU 可以出现在多条商品行。
        UniqueConstraint(
            "order_id",
            "line_id",
            name="uq_oms_order_items_order_id_line_id",
        ),
        # 从数据库层约束原购买件数，防止导入零件或负件数。
        CheckConstraint("quantity > 0", name="ck_oms_order_items_quantity_positive"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)

    # 外键指向 OMS 库已有的订单头。有商品行时拒绝删除对应的订单头。
    order_id: Mapped[int] = mapped_column(
        ForeignKey("oms_orders.id", ondelete="RESTRICT"),
        nullable=False,
    )

    # line_id、sku、quantity 对应现有商品明细 API 的三个字段。
    line_id: Mapped[str] = mapped_column(String(64), nullable=False)
    sku: Mapped[str] = mapped_column(String(64), nullable=False)
    quantity: Mapped[int] = mapped_column(nullable=False)

    # 从商品行反向关联到订单头，与 OmsOrder.items 对应。
    order: Mapped[OmsOrder] = relationship(
        back_populates="items",
        lazy="raise",
    )


# 秒杀专属信息独立存表，历史订单无需补造购买编号或支付状态。
class OmsSaleOrder(OmsBase, TimestampMixin):
    __tablename__ = "oms_sale_orders"

    __table_args__ = (
        # 限制订单状态，避免写入错误的业务状态。
        CheckConstraint(
            "status IN ('pending_payment','cancelled','stock_confirmed')",
            name="ck_oms_sale_status",
        ),

        # 后台任务按订单状态筛选，再按请求编号分页。
        Index(
            "ix_oms_sale_open",
            "status",
            "request_id",
        ),
    )

    # 购买请求编号作为主键。
    # 同一个请求即使被消费者处理多次，也只能关联一张订单。
    request_id: Mapped[UUID] = mapped_column(
        Uuid(),
        primary_key=True,
    )

    # 关联已有的 OMS 订单头。
    # unique=True 保证一个订单头只能绑定一次秒杀购买。
    order_id: Mapped[int] = mapped_column(
        ForeignKey(
            "oms_orders.id",
            ondelete="RESTRICT",
        ),
        unique=True,
    )

    # 保存租户、活动、仓库等购买来源。
    # 消息重投时需要核对这些字段。
    tenant_id: Mapped[str] = mapped_column(String(64))

    campaign_id: Mapped[str] = mapped_column(String(64))

    warehouse_id: Mapped[str] = mapped_column(String(64))

    # 记录原始 Redis Stream 消息编号。
    admission_stream_id: Mapped[str] = mapped_column(
        String(41)
    )

    # 使用库存预占的原始截止时间。
    # 重试建单不能重新获得 15 分钟的预占期限。
    expires_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=6)
    )

    # 保存当前秒杀订单业务状态。
    status: Mapped[str] = mapped_column(
        String(24)
    )