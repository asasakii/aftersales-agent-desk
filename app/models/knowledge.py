from sqlalchemy import Integer,String,Text,ForeignKey # 整数列类型，字符串列，文本列
from sqlalchemy.orm import Mapped,mapped_column,relationship
from app.models.base import Base, TimestampMixin

class KnowledgeDocument(Base, TimestampMixin):
    __tablename__ = "knowledge_documents"
    
    id:Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    document_id: Mapped[str] = mapped_column(
        String(64), unique=True, index=True, nullable=False, comment="业务文档ID"
    )
    title: Mapped[str] = mapped_column(
        String(255), nullable=False, comment="文档标题"
    )
    source_type: Mapped[str] = mapped_column(
        String(32), default="manual", nullable=False, comment="来源类型：manual/upload/url/system"
    ) #来源类型
    source_uri: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="来源地址"
    ) #来源地址
    status: Mapped[str] = mapped_column(
        String(32), default="active", nullable=False, comment="状态：active/inactive/deleted"
    ) #文档是否启用
    index_status: Mapped[str] = mapped_column(
        String(32), default="pending", nullable=False, comment="索引状态：pending/indexing/active/failed"
    ) #索引处理进度,默认待处理
    index_error: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="索引失败原因"
    ) #在有失败原因时记录详情
    version: Mapped[int] = mapped_column(
        Integer, default=1, nullable=False, comment="文档版本"
    )
    content_hash: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="文档内容哈希"
    )
    """类名放在引号里，是因为 Python 执行到 KnowledgeDocument 时，下面的 KnowledgeChunk 类还没有定义。SQLAlchemy 配置两个模型时会解析这个名字。"""
    chunks: Mapped[list["KnowledgeChunk"]] = relationship(
        back_populates="document", cascade="all, delete-orphan"
    )
    """
    双向 ORM 关系用 back_populates 配对,
    cascade="all, delete-orphan" 是文档端的 ORM 规则。all 不包含 delete-orphan
    例如，一个已持久化的切片从所属文档的 chunks 移除后，
    SQLAlchemy 可以在会话 flush 时删除那条失去父对象的切片记录。 session.flush：翻译成sql并执行
    """
    
    
class KnowledgeChunk(Base, TimestampMixin):
    __tablename__ = "knowledge_chunks"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    chunk_id: Mapped[str] = mapped_column(
        String(64), unique=True, index=True, nullable=False, comment="业务切片ID"
    )
    """ondelete="CASCADE" 将来在 MySQL 删除父文档记录时，数据库会一并删除关联切片。"""
    document_id: Mapped[str] = mapped_column(
        ForeignKey("knowledge_documents.document_id", ondelete="CASCADE"),
        index=True, nullable=False, comment="业务文档ID",
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False, comment="切片序号")
    content: Mapped[str] = mapped_column(Text, nullable=False, comment="切片文本内容")
    heading_path: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="标题路径"
    )
    metadata_json: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="扩展元数据JSON"
    )
    token_count: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="token 数量"
    )
    milvus_vector_id: Mapped[str | None] = mapped_column(
        String(128), index=True, nullable=True, comment="Milvus 向量ID"
    )
    status: Mapped[str] = mapped_column(
        String(32), default="active", nullable=False, comment="状态：active/inactive/deleted"
    )

    document: Mapped["KnowledgeDocument"] = relationship(back_populates="chunks")
    