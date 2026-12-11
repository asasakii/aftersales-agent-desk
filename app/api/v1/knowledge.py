import json
#Query(default=20, ge=1, le=100) 声明一个查询参数：省略时取 20，显式提供时允许 1～100
from fastapi import APIRouter, Depends, Query
#`APIRouter(prefix="/knowledge")` 创建一组共用地址前缀的路由。
#`Depends(get_db)` 声明数据库会话由 get_db 提供。这里传函数本身，由 FastAPI 在处理请求时调用。
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette import EventSourceResponse
#FastAPI 路由里用来返回 SSE 流式响应的对象

from app.core.database import get_db
from app.core.exceptions import AppException
from app.schemas.knowledge import RagQueryRequest
from app.services.rag_service import RagService

from app.core.response import ApiResponse, success_response
from app.schemas.knowledge import RagAnswerResponse, RagQueryRequest
from app.models.knowledge import KnowledgeChunk, KnowledgeDocument

from app.schemas.knowledge import (
    KnowledgeSearchRequest,
    KnowledgeSearchResponse,
    RagAnswerResponse,
    RagQueryRequest,
    KnowledgeBm25SearchRequest,
    KnowledgeBm25SearchResponse,
    KnowledgeHybridSearchRequest,
    KnowledgeHybridSearchResponse,
    CreateKnowledgeDocumentRequest,
    KnowledgeChunkResponse,
    KnowledgeDocumentResponse,
    KnowledgeDocumentDetailResponse,
    KnowledgeDocumentListItem,
)
from app.services.knowledge_service import KnowledgeService, require_parse_task_result
from app.core.config import settings
from app.models.document_parse_task import DocumentParseTask
from app.schemas.document_parse_task import (
    CreateDocumentParseTaskRequest,
    DocumentParseTaskResponse,
)
from app.services.mineru_service import MinerUService
from sqlalchemy import select

router = APIRouter(prefix="/knowledge", tags=["knowledge"])

#定义了创建文档解析任务的 HTTP 入口  负责创建任务并拿到编号
@router.post("/parse-tasks", response_model=ApiResponse[DocumentParseTaskResponse])
async def create_document_parse_task(
    request: CreateDocumentParseTaskRequest,
    db: AsyncSession = Depends(get_db),
):
    model_version = request.model_version or settings.mineru_model_version
    language = request.language or settings.mineru_language

    mineru_result = await MinerUService().create_parse_task(
        file_url=request.file_url,
        data_id=request.data_id,
        page_ranges=request.page_ranges,
        model_version=model_version,
        language=language,
    )

    provider_data = mineru_result.get("data")
    task_id = (
        provider_data.get("task_id")
        if isinstance(provider_data, dict)
        else None
    )
    if not isinstance(task_id, str) or not task_id.strip():
        raise AppException(
            message="MinerU response missing task_id",
            code=502,
            status_code=502,
        )

    task = DocumentParseTask(
        task_id=task_id,
        file_name=request.file_name,
        file_url=request.file_url,
        parse_engine="mineru",
        model_version=model_version,
        language=language,
        status="submitted",
        result_json=json.dumps(mineru_result, ensure_ascii=False),
    )
    db.add(task)
    await db.commit()
    await db.refresh(task) #得到creat_at

    data = DocumentParseTaskResponse.model_validate(task, from_attributes=True)
    return success_response(data)

#根据task_id查找MySQL。客户端查已有解析任务的进度
@router.get(
    "/parse-tasks/{task_id}",
    response_model=ApiResponse[DocumentParseTaskResponse],
)
async def get_document_parse_task(
    task_id: str,
    db: AsyncSession = Depends(get_db),
):
    statement = select(DocumentParseTask).where(
        DocumentParseTask.task_id == task_id
    )
    task = (await db.scalars(statement)).one_or_none()

    if task is None:
        raise AppException(
            message=f"Task ID: {task_id} not found",
            code=404,
            status_code=404,
        )
    """
    task：“这份 PDF 的解析任务在我们项目里记录到了哪一步”
    done 表示解析完成，可以下载 ZIP。
    知识库入库成功后，本地状态才会变成 indexed
    """
    if task.status != "indexed":
        mineru_result = await MinerUService().get_parse_task(task_id)
        provider_data = mineru_result.get("data")
        if not isinstance(provider_data, dict):
            raise AppException(
                message="MinerU response missing task data",
                code=502,
                status_code=502,
            )

        #防止另一个请求已经完成了后面的文档入库操作
        await db.refresh(task, with_for_update=True)
        if task.status != "indexed":
            task.status = provider_data.get("state") or task.status
            task.full_zip_url = (
                provider_data.get("full_zip_url") or task.full_zip_url
            )
            task.result_json = json.dumps(mineru_result, ensure_ascii=False)
            task.error_message = (
                provider_data.get("err_msg") or "MinerU parse failed"
                if task.status == "failed"
                else None
            )

        await db.commit()
        await db.refresh(task)

    data = DocumentParseTaskResponse.model_validate(task, from_attributes=True)
    return success_response(data)


@router.post("/documents", response_model=ApiResponse[KnowledgeDocumentResponse])
async def create_knowledge_document(
    request: CreateKnowledgeDocumentRequest,
    db: AsyncSession = Depends(get_db),
):
    service = KnowledgeService()
    document, chunks = await service.create_document(db, request)
    
    return success_response(await _build_created_document_response(db, document, chunks))
    
async def _build_created_document_response(
    db: AsyncSession,
    document: KnowledgeDocument,
    chunks: list[KnowledgeChunk],
) -> KnowledgeDocumentResponse:
    await db.refresh(document, attribute_names=["created_at"])
    return KnowledgeDocumentResponse(
        document_id=document.document_id,
        title=document.title,
        source_type=document.source_type,
        source_uri=document.source_uri,
        status=document.status,
        index_status=document.index_status,
        index_error=document.index_error,
        version=document.version,
        chunk_count=len(chunks),
        created_at=document.created_at,
        chunks=[
            KnowledgeChunkResponse.model_validate(chunk, from_attributes=True)
            for chunk in chunks
        ],
    )

#客户端传入已有的 task_id，让项目把这项任务生成的 Markdown 入库
@router.post(
    "/parse-tasks/{task_id}/index",
    response_model=ApiResponse[KnowledgeDocumentResponse],
)
async def index_document_parse_task(
    task_id: str,
    db: AsyncSession = Depends(get_db),
):
    statement = select(DocumentParseTask).where(
        DocumentParseTask.task_id == task_id
    )
    task = (await db.scalars(statement)).one_or_none()
    zip_url = require_parse_task_result(task)

    parse_task_db_id = task.id
    file_name = task.file_name
    file_url = task.file_url
    await db.rollback()
    """
    前面查任务已经开启了一个数据库事务，而下一步要等网络下载 ZIP。 
    这里先用 rollback() 结束这段查询事务，下载时就不用一直占着数据库连接。
    """
    markdown = await MinerUService().download_and_extract_markdown(zip_url)
    request = CreateKnowledgeDocumentRequest(
        title=file_name,
        content=markdown,
        source_type="mineru",
        source_uri=file_url,
    )

    document, chunks = await KnowledgeService().create_document(
        db, request, parse_task_db_id=parse_task_db_id
    )
    return success_response(await _build_created_document_response(db, document, chunks))

#查询参数是客户端写在 URL 的 ? 后面、传给接口的选项
@router.get("/documents", response_model=ApiResponse[list[KnowledgeDocumentListItem]])
async def list_knowledge_documents(
    status: str | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    service = KnowledgeService()
    items = await service.list_documents(db, status=status, limit=limit, offset=offset)
    data = []
    for item in items:
        document = item["document"]
        summary = KnowledgeDocumentListItem(
            document_id=document.document_id,
            title=document.title,
            source_type=document.source_type,
            source_uri=document.source_uri,
            status=document.status,
            index_status=document.index_status,
            index_error=document.index_error,
            version=document.version,
            chunk_count=item["chunk_count"],
            created_at=document.created_at,
            updated_at=document.updated_at,
        )
        data.append(summary)
    return success_response(data)
    
def _build_knowledge_document_detail(
    document: KnowledgeDocument,
    chunks: list[KnowledgeChunk],
) -> KnowledgeDocumentDetailResponse:
    chunk_items = [
        KnowledgeChunkResponse.model_validate(chunk, from_attributes=True)
        for chunk in chunks
    ]
    return KnowledgeDocumentDetailResponse(
        document_id=document.document_id,
        title=document.title,
        source_type=document.source_type,
        source_uri=document.source_uri,
        status=document.status,
        index_status=document.index_status,
        index_error=document.index_error,
        version=document.version,
        content_hash=document.content_hash,
        chunk_count=len(chunks),
        created_at=document.created_at,
        updated_at=document.updated_at,
        chunks=chunk_items,
    )


@router.get(
    "/documents/{document_id}",
    response_model=ApiResponse[KnowledgeDocumentDetailResponse],
)
async def get_knowledge_document_detail(
    document_id: str,
    db: AsyncSession = Depends(get_db),
):
    result = await KnowledgeService().get_document_detail(db, document_id)
    if result is None:
        raise AppException(
            message="Knowledge document not found", code=404, status_code=404
        )

    document, chunks = result
    return success_response(_build_knowledge_document_detail(document, chunks))


@router.post(
    "/documents/{document_id}/retry-index",
    response_model=ApiResponse[KnowledgeDocumentDetailResponse],
)
async def retry_knowledge_document_index(
    document_id: str,
    db: AsyncSession = Depends(get_db),
):
    service = KnowledgeService()
    try:
        result = await service.retry_index_document(db, document_id)
    except ValueError as exc:
        raise AppException(message=str(exc), code=400, status_code=400) from exc

    if result is None:
        raise AppException(
            message="Knowledge document not found", code=404, status_code=404
        )

    document, chunks = result
    return success_response(_build_knowledge_document_detail(document, chunks))


"""
让一个异步生成器连续读取服务层事件，每读到一条，就交出一条对应的 SSE 消息
SSE 是 Server-Sent Events，中文叫服务器发送事件。
"""
async def event_generator(events):
    async for event in events:
        event_type = event["type"]
        
        if event_type == "sources":
            payload = {
                "sources": event["sources"],
                "retrieval_mode": event.get("retrieval_mode"),
            }
        elif event_type == "token":
            payload = {"content": event["content"]}
        elif event_type == "done":
            payload = {"message": "done"}
        else:
            continue

        yield {
            "event": event_type,
            "data": json.dumps(payload, ensure_ascii=False),
        }
    

"""
KnowledgeSearchRequest      提供 request.query 和 request.top_k
         ↓
KnowledgeService.search()   返回命中列表 hits
         ↓
KnowledgeSearchResponse     从请求取 query，从服务取 results=hits
         ↓
success_response(data)      客户端读到 {"code": 0, "message": "success", "data": ...}
"""
@router.post("/search", response_model=ApiResponse[KnowledgeSearchResponse])
async def search_knowledge(request: KnowledgeSearchRequest):
    service = KnowledgeService()
    hits = await service.search(query=request.query, top_k=request.top_k)
    data = KnowledgeSearchResponse(query=request.query, results=hits)
    return success_response(data)
    
    
@router.post("/bm25-search",response_model = ApiResponse[KnowledgeBm25SearchResponse])
async def bm25_search_knowledge(request: KnowledgeBm25SearchRequest):
    service = KnowledgeService()
    hits = await service.bm25_search(query=request.query, top_k=request.top_k)
    data = KnowledgeBm25SearchResponse(query=request.query, results=hits)
    return success_response(data)
    
    
@router.post("/hybrid-search", response_model=ApiResponse[KnowledgeHybridSearchResponse])
async def hybrid_search_knowledge(request: KnowledgeHybridSearchRequest):
    service = KnowledgeService()
    hits = await service.hybrid_search(
        query=request.query,
        top_k=request.top_k,
        vector_weight=request.vector_weight,
    )
    data = KnowledgeHybridSearchResponse(query=request.query, results=hits)
    return success_response(data)
    
@router.post("/rag", response_model = ApiResponse[RagAnswerResponse])
async def rag_answer(
    request: RagQueryRequest, #FastAPI，先把客户端发来的请求体校验成一个 RagQueryRequest 对象，再把这个对象传给你的路由函数
    db: AsyncSession = Depends(get_db),
):
    service = RagService(db)
    result = await service.answer(query=request.query, top_k=request.top_k)
    data = RagAnswerResponse.model_validate(result)
    return success_response(data)
    
    
@router.post("/rag/stream")
async def rag_answer_stream(request: RagQueryRequest, db: AsyncSession = Depends(get_db)):
    service = RagService(db)
    events = service.stream_answer(query=request.query, top_k=request.top_k)
    messages = event_generator(events=events)
    return EventSourceResponse(messages)
    #路由 return 后，响应对象会继续迭代这个生成器，拿到一个事件就发送一个