from sqlalchemy import Integer, String, Text #定义整数列
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin

"""
记录一次知识库问答的全过程：用户问了什么、用了哪种方式检索资料、重排有没有成功、最后答了什么，以及失败时的原因。
"""
class RagLog(Base, TimestampMixin):
    __tablename__ = "rag_logs"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    trace_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)

    query: Mapped[str] = mapped_column(Text, nullable=False)
    answer: Mapped[str | None] = mapped_column(Text, nullable=True)
    sources_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    top_k: Mapped[int] = mapped_column(Integer, nullable=False)
    model_name: Mapped[str | None] = mapped_column(String(128), nullable=True)

    #重排（rerank）就是把已经找到的政策片段，结合用户问题重新打分、调整顺序。
    #重排发生在检索完成后、把政策正文交给回答模型之前。
    retrival_mode: Mapped[str | None] = mapped_column(String(32), nullable=True)

    rerank_enabled: Mapped[bool] = mapped_column(default=False, nullable=False)
    rerank_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    rerank_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    rerank_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    status: Mapped[str] = mapped_column(String(32), default="success", nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    