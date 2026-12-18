from datetime import datetime

from sqlalchemy import JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


# 购买者提交的补发工单申请。保存原始审批对象，审核接口只接收决定。
class SupportReview(Base, TimestampMixin):
    __tablename__ = "support_reviews"

    # 相同用户的相同申请键只产生一个审批对象。
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64))
    order_no: Mapped[str] = mapped_column(String(64))
    details: Mapped[dict] = mapped_column(JSON)
    expires_at: Mapped[datetime]
    status: Mapped[str] = mapped_column(String(16))
    reviewer: Mapped[str | None] = mapped_column(String(64))
    ticket_no: Mapped[str | None] = mapped_column(String(64), unique=True)
