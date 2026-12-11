from sqlalchemy import String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin

"""
MySQL 中 document_parse_tasks 表的模型。
每条记录跟踪一次文档解析任务，从提交给 MinerU，到拿到解析结果，再到知识库入库
"""
class DocumentParseTask(Base, TimestampMixin):
    # MySQL 表名。创建时间和更新时间由 TimestampMixin 提供。
    __tablename__ = "document_parse_tasks"

    # 本地任务记录的主键，由 MySQL 自增生成。
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)

    # MinerU 返回的任务编号，用于查询解析进度，每个编号只保存一条记录。
    task_id: Mapped[str] = mapped_column(String(128), unique=True, index=True)

    # 原始文档的文件名，例如「退货政策.pdf」。
    file_name: Mapped[str] = mapped_column(String(255))

    # 提交给 MinerU 的原始文档下载地址。
    file_url: Mapped[str] = mapped_column(String(1024))

    # 负责解析文档的引擎，默认使用 MinerU。
    parse_engine: Mapped[str] = mapped_column(String(32), default="mineru")

    # 提交任务时选择的解析模型，例如 "pipeline" 或 "vlm"。
    model_version: Mapped[str] = mapped_column(String(32))

    # 提交任务时指定的文档语言，可为空。
    language: Mapped[str | None] = mapped_column(String(32))

    # 本地记录的任务状态，刚提交时默认为 "submitted"。
    status: Mapped[str] = mapped_column(String(32), default="submitted")

    # MinerU 返回的结果压缩包下载地址，解析完成后可从中读取 Markdown。
    full_zip_url: Mapped[str | None] = mapped_column(String(1024))

    # 保存为 JSON 字符串的 MinerU 响应，可用于查看解析详情。
    result_json: Mapped[str | None] = mapped_column(Text)

    # 知识库入库成功后回填的文档业务编号，入库前为空。
    document_id: Mapped[str | None] = mapped_column(String(64), index=True)

    # 任务失败时记录的错误信息，无错误时可为空。
    error_message: Mapped[str | None] = mapped_column(Text)