from sqlalchemy import String,Text
from sqlalchemy.orm import Mapped,mapped_column
from app.models.base import Base, TimestampMixin

class TicketLog(Base, TimestampMixin):
    __tablename__ = "ticket_logs"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    ticket_no: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    to_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    operator_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    remark: Mapped[str | None] = mapped_column(Text, nullable=True)
    trace_id: Mapped[str | None] = mapped_column(
        String(64), index=True, nullable=True
    )