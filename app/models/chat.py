from sqlalchemy import ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.models.base import Base, TimestampMixin

class ChatSession(Base, TimestampMixin):
    __tablename__ = "chat_sessions"
    
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    user_id: Mapped[str | None] = mapped_column(String(64), index=True)
    channel: Mapped[str] = mapped_column(String(32), default="web")
    status: Mapped[str] = mapped_column(String(32), default="active")
    summary: Mapped[str | None] = mapped_column(Text)
    #all 表示多种 ORM 操作会沿着这条关系传给消息。其中包括删除。
    #delete-orphan 表示当一条消息从它所属会话的 messages 集合中移除、没有重新关联到其他会话时，SQLAlchemy 会在 flush() 时删除这条消息
    messages: Mapped[list["ChatMessage"]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
    )
    

class ChatMessage(Base, TimestampMixin):
    __tablename__ = "chat_messages"
    
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(
        ForeignKey("chat_sessions.id", ondelete="CASCADE"),
        index=True,
    )
    role: Mapped[str] = mapped_column(String(32))
    content: Mapped[str] = mapped_column(Text)
    message_type: Mapped[str] = mapped_column(String(32), default="text")
    trace_id: Mapped[str | None] = mapped_column(String(64), index=True)

    session: Mapped["ChatSession"] = relationship(back_populates="messages")
    
    

