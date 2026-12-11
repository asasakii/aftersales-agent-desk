from sqlalchemy import String,Text #Text适合存储较长的工单描述
from sqlalchemy.orm import Mapped,mapped_column
from app.models.base import Base,TimestampMixin

class Ticket(Base,TimestampMixin):
    __tablename__ = "tickets"
    id: Mapped[int] = mapped_column(primary_key = True, index = True)
    ticket_no: Mapped[str] = mapped_column(String(64), unique = True, index = True, nullable = False) #`ticket_no` 唯一，因为它标识一张工单
    user_id: Mapped[str|None] = mapped_column(String(64), index = True, nullable = True)
    order_no: Mapped[str|None] = mapped_column(String(64), index = True, nullable = True) #`order_no` 可以重复，因为同一笔订单可能先有物流问题，后来又有退款问题。
    session_id: Mapped[str|None] = mapped_column(String(64), index = True, nullable = True)
    trace_id: Mapped[str|None] = mapped_column(String(64), index = True, nullable = True)
    issue_type: Mapped[str] = mapped_column(String(32), nullable = False)
    title: Mapped[str] = mapped_column(String(255), nullable = False)
    description: Mapped[str] = mapped_column(Text, nullable = False)
    priority: Mapped[str] = mapped_column(String(32), default = "medium", nullable = False)
    status: Mapped[str] = mapped_column(String(32), default = "open", nullable = False)
    source: Mapped[str] = mapped_column(String(32), default = "api", nullable = False)
    