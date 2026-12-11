from datetime import datetime

from pydantic import BaseModel, Field


class CreateDocumentParseTaskRequest(BaseModel):
    file_name: str = Field(min_length=1, max_length=255)
    file_url: str = Field(min_length=1, max_length=1024)
    model_version: str | None = Field(default=None, max_length=32)
    language: str | None = Field(default=None, max_length=32)
    data_id: str | None = None
    page_ranges: str | None = None


class DocumentParseTaskResponse(BaseModel):
    task_id: str
    file_name: str
    file_url: str #指向原始文件
    parse_engine: str
    model_version: str
    language: str | None
    status: str
    full_zip_url: str | None #指向解析结果的zip，里面有md
    document_id: str | None
    error_message: str | None
    created_at: datetime
    updated_at: datetime