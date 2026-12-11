import json
import hashlib
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select,func
#func是SQL 函数构造对象
from app.models.knowledge import KnowledgeChunk,KnowledgeDocument
from app.schemas.knowledge import CreateKnowledgeDocumentRequest
from app.services.markdown_splitter import split_markdown_with_fallback

import asyncio
import logging
from collections.abc import Awaitable, Callable
"""`Callable[[], str]` 表示一个无需参数、返回字符串的可调用对象"""
"""`Awaitable[str]` 表示一个可以 await、等待结束后得到字符串的对象"""
from typing import TypeVar
"""`T = TypeVar("T")` 创建一个类型变量，用它表示「操作等待后的结果类型」和「重试函数返回的类型」相同"""
from app.core.config import settings

from app.services.embedding_service import EmbeddingService
from app.services.milvus_service import MilvusService
from app.services.elasticsearch_service import ElasticsearchService
from app.core.exceptions import AppException
from app.models.document_parse_task import DocumentParseTask

logger = logging.getLogger(__name__)
T = TypeVar("T")


"""函数接收一个校验过的请求对象和一个文档编号，返回 KnowledgeChunk 对象列表"""
def _build_knowledge_chunks(
    request: CreateKnowledgeDocumentRequest,
    document_id: str,
) -> list[KnowledgeChunk]:
    chunks: list[KnowledgeChunk] = []

    for index, payload in enumerate(split_markdown_with_fallback(request.content)):
        content = payload["content"]
        heading_path = payload["heading_path"]
        metadata = {
            "title": request.title,
            "source_type": request.source_type,
            "heading_path": heading_path,
        } #元数据
        chunk = KnowledgeChunk(
            chunk_id=f"CHK{uuid4().hex[:16].upper()}",
            document_id=document_id,
            chunk_index=index,
            content=content,
            heading_path=heading_path,
            token_count=max(1, len(content) // 4),
            metadata_json=json.dumps(metadata, ensure_ascii=False),
            status="active",
        )
        chunks.append(chunk)

    return chunks
    
    
"""函数接收已有的异步数据库会话 db 和校验过的 request。调用后得到一对值：写入的文档对象和它的切片列表。"""
async def _insert_knowledge_document(
    db: AsyncSession,
    request: CreateKnowledgeDocumentRequest,
) -> tuple[KnowledgeDocument, list[KnowledgeChunk]]:
    document = KnowledgeDocument(
        document_id=f"DOC{uuid4().hex[:16].upper()}",
        title=request.title,
        source_type=request.source_type,
        source_uri=request.source_uri,
        status="inactive",
        index_status="pending",
        index_error=None,
        version=1,
        content_hash=hashlib.sha256(request.content.encode("utf-8")).hexdigest(), # 把数据计算SHA-256，返回 64 个十六进制字符组成的字符串
    )
    """content_hash是文档正文的指纹。同一份 request.content 会算出同一个哈希值。"""
    db.add(document)
    await db.flush()

    chunks = _build_knowledge_chunks(request, document.document_id)
    db.add_all(chunks)
    await db.flush()

    return document, chunks


""" 
texts = [chunk.content for chunk in chunks]
async def generate_embeddings():
    return await embedding_service.embed_documents(texts)
embeddings = await _run_with_retry("embedding", generate_embeddings)
"""
async def _run_with_retry(
    operation_name: str,
    operation: Callable[[], Awaitable[T]],
) -> T:
    max_attempts = settings.knowledge_index_max_retries
    base_seconds = settings.knowledge_index_retry_base_seconds
    last_error: Exception | None = None #Python 内置的异常类
    for attempt in range(1, max_attempts + 1):
        try:
            return await operation()
        #如果上面的是异常
        except Exception as exc:
            last_error = exc
            logger.warning(
                "Knowledge index operation failed | operation=%s | attempt=%s/%s | error=%s",
                operation_name, attempt, max_attempts, exc,
            )
            if attempt == max_attempts:
                break
            await asyncio.sleep(base_seconds * attempt)

    raise RuntimeError(
        f"Knowledge index operation failed after {max_attempts} attempts: "
        f"{operation_name}: {last_error}"
    ) from last_error
    #会先显示原始 last_error 和它的出错位置，再显示重试函数抛出的 RuntimeError


"""embed_documents: Callable[[list[str]], Awaitable[list[list[float]]]]
#                            输入一批文本              等待后得到一批向量"""
async def _embed_knowledge_chunks(
    chunks: list[KnowledgeChunk],
    embed_documents: Callable[[list[str]], Awaitable[list[list[float]]]]
) -> list[list[float]]:
    if not chunks:
        return []
    texts = [chunk.content for chunk in chunks]
    #因为_run_with_retry传入的函数是peration: Callable[[], Awaitable[T]] 空输入
    async def generate_embeddings() -> list[list[float]]:
        return await embed_documents(texts)
    return await _run_with_retry("embedding",generate_embeddings)
    

"""函数输入chunk的列表，替换了chunks的content为embedding，再返回更新后的包含五个键的字典列表 strict=True 要求两个列表一样长"""
def _build_milvus_payloads(
    chunks: list[KnowledgeChunk],
    embeddings: list[list[float]],
) -> list[dict]:
    payloads: list[dict] = []
    for chunk, embedding in zip(chunks, embeddings, strict = True):
        payloads.append({
            "chunk_id": chunk.chunk_id,
            "document_id": chunk.document_id,
            "heading_path": chunk.heading_path,
            "content": chunk.content,
            "embedding": embedding,
        })
    return payloads

#这个函数负责把切片和对应的向量写进 Milvus，再把 Milvus 返回的主键填回切片对象
async def _index_milvus_chunks(
    chunks: list[KnowledgeChunk],
    embeddings: list[list[float]],
    insert_chunks: Callable[[list[dict]], list[str]],
) -> list[str]:
    payloads = _build_milvus_payloads(chunks, embeddings)
    if not payloads:
        return []

    async def insert_milvus() -> list[str]:
        #把同步的 Milvus 写入放到工作线程里执行
        ## 工作线程实际执行的是 insert_chunks(payloads)
        return await asyncio.to_thread(insert_chunks, payloads)

    vector_ids = await _run_with_retry("milvus_insert", insert_milvus)
    if len(vector_ids) != len(chunks):
        raise ValueError(f"Expected {len(chunks)} Milvus IDs, received {len(vector_ids)}")

    for chunk, vector_id in zip(chunks, vector_ids, strict=True):
        chunk.milvus_vector_id = vector_id
    return vector_ids

#输入KnowledgeChunk对象和一个方法，这个方法负责把一批已经切好的政策段落写入 Elasticsearch
async def _index_elasticsearch_chunks(
    chunks: list[KnowledgeChunk],
    index_chunks: Callable[[list[dict]], Awaitable[dict]], #elasticsearch_service.py
) -> None:
    if not chunks:
        return

    payloads = []
    for chunk in chunks:
        payloads.append({
            "chunk_id": chunk.chunk_id,
            "document_id": chunk.document_id,
            "heading_path": chunk.heading_path,
            "content": chunk.content,
            "status": chunk.status,
        })
    async def index_batch() -> None:
        result = await index_chunks(payloads)
        # 在这里检查 errors 是否非空，或 success_count 是否不等于 len(payloads)
        success_count = result["success_count"]
        errors = result["errors"]
        expected_count = len(payloads)
        if errors or success_count != expected_count:
            raise RuntimeError(
                f"Elasticsearch 写入不完整，实际成功数 {success_count}，"
                f"预期写入数 {expected_count}，错误详情 {errors}"
            )
        # 任意一个条件成立，就 raise RuntimeError(...)，消息中带上实际成功数和预期数

    await _run_with_retry("elasticsearch_index", index_batch)
    #_run_with_retry仅在没有返回成功时候抛出异常，而index_chunks有errors也会返回，所以采用如上写法


def _merge_hybrid_results(
    vector_results: list[dict],
    bm25_results: list[dict],
    vector_weight: float = 0.7
) -> list[dict]:
    merged: dict[str,dict] = {}
    for item in vector_results:
        chunk_id = item["chunk_id"]
        raw_score = float(item["score"] or 0)
        vector_score = max(0.0,min(1.0,raw_score))
        merged[chunk_id] = {
            "chunk_id": chunk_id,
            "document_id": item["document_id"],
            "heading_path": item.get("heading_path"),
            "content": item["content"],
            "vector_score": vector_score,
            "bm25_score": 0.0,
            "match_type": "vector",
        }
    bm25_scores = [float(item["score"] or 0) for item in bm25_results]
    max_bm25_score = max(bm25_scores, default=0.0)
    for item in bm25_results:
        chunk_id = item["chunk_id"] 
        raw_score = float(item["score"] or 0)
        if max_bm25_score > 0:
            bm25_score = raw_score / max_bm25_score
        else:
            bm25_score = 0.0
        if chunk_id in merged:
            merged[chunk_id]["bm25_score"] = bm25_score
            merged[chunk_id]["match_type"] = "hybrid"
        else:
            merged[chunk_id] = {
                "chunk_id": chunk_id,
                "document_id": item["document_id"],
                "heading_path": item.get("heading_path"),
                "content": item["content"],
                "vector_score": 0.0,
                "bm25_score": bm25_score,
                "match_type": "bm25",
            }
    results = list(merged.values())
    for item in results: #计算最终分数
        item["score"] = item["vector_score"] * vector_weight + item["bm25_score"] * (1 - vector_weight) 
    results.sort(key=lambda item: item["score"], reverse=True) #降序
    return results

#检查 document.index_status 和 chunks
#通过资格检查，说明“可以开始重试”
def _validate_index_retry(
    document: KnowledgeDocument,
    chunks: list[KnowledgeChunk],
) -> None:
    if document.index_status != "failed":
        raise ValueError("Only failed knowledge documents can be retried")
    if not chunks:
        raise ValueError("Knowledge document has no chunks to retry")

#从 chunks 收集已有的 milvus_vector_id  
#清理对应的旧向量，因为重新创建索引时候会重复生成向量
async def _clear_old_vectors_for_retry(
    document_id: str,
    chunks: list[KnowledgeChunk],
    milvus_service: MilvusService,
) -> None:
    old_vector_ids = [
        chunk.milvus_vector_id
        for chunk in chunks
        if chunk.milvus_vector_id
    ]
    try:
        await asyncio.to_thread(milvus_service.delete_by_ids, old_vector_ids)
    except Exception as exc:
        logger.warning("Delete old Milvus vectors failed for %s: %s", document_id, exc)

    for chunk in chunks:
        chunk.milvus_vector_id = None

#把一批已经切好的政策片段写进两个检索系统：向量写进 Milvus，文本写进 Elasticsearch
async def _index_chunks(
    chunks: list[KnowledgeChunk],
    milvus_service: MilvusService,
) -> list[str]:
    if not chunks:
        return []
    embeddings = await _embed_knowledge_chunks(
        chunks, EmbeddingService().embed_documents
    )
    vector_ids = await _index_milvus_chunks(
        chunks, embeddings, milvus_service.insert_chunks
    )
    # 这里放现有的 Elasticsearch 写入和 finally 关闭逻辑
    #写进 Elasticsearch，让 BM25 能搜到它们
    elasticsearch_service = ElasticsearchService()
    try:
        await _index_elasticsearch_chunks(
            chunks, elasticsearch_service.index_chunks
        )
    finally:
        await elasticsearch_service.close()
    return vector_ids

#检查函数 路由和服务会各用一次
def require_parse_task_result(task: DocumentParseTask | None) -> str:
    if task is None: #任务存在吗？
        raise AppException(
            message="Document parse task not found", code=404, status_code=404
        )
    #任务是否已入库？
    if task.document_id is not None or task.status == "indexed":
        raise AppException(
            message="Document parse task already indexed", code=400, status_code=400
        )
    #MinerU 已经解析完成了吗？
    if task.status != "done":
        raise AppException(
            message=f"Document parse task is not done: {task.status}",
            code=400,
            status_code=400,
        )
    #有结果 ZIP 的下载地址吗？
    if not task.full_zip_url:
        raise AppException(
            message="Document parse task full_zip_url is empty",
            code=400,
            status_code=400,
        )
    return task.full_zip_url


class KnowledgeService:
    #把一份政策文档录入知识库并建立索引
    async def create_document(
        self,
        db: AsyncSession,
        request: CreateKnowledgeDocumentRequest,
        *,
        parse_task_db_id: int | None = None, #数据库整数主键
    ) -> tuple[KnowledgeDocument, list[KnowledgeChunk]]:
        index_failure: Exception | None = None #暂存建索引错误
        milvus_service: MilvusService | None = None
        vector_ids: list[str] = []
        final_flush_failed = False
        try:
            async with db.begin(): #用来把几次 MySQL 修改放在同一个事务里
                parse_task = None #解析任务
                if parse_task_db_id is not None:
                    """
                    当前的 SQLAlchemy 会话 db 正在管理parse_task这个对象
                    并知道它对应 document_parse_tasks 表里的哪一行
                    """
                    parse_task = await db.get(
                        DocumentParseTask,
                        parse_task_db_id,
                        populate_existing=True, #要求重新读取数据库中的字段
                        with_for_update=True, #在当前事务中锁住这一行
                    )
                    require_parse_task_result(parse_task)
                document, chunks = await _insert_knowledge_document(db, request)
                document.index_status = "indexing"
                await db.flush()

                try:
                    if chunks:
                        if chunks:
                            milvus_service = MilvusService()
                            vector_ids = await _index_chunks(chunks, milvus_service)
                except Exception as exc:
                    document.status = "inactive"
                    document.index_status = "failed"
                    document.index_error = str(exc)[:4000]
                    index_failure = exc
                else:
                    document.status = "active"
                    document.index_status = "active"
                    document.index_error = None
                    if parse_task is not None:
                        parse_task.document_id = document.document_id
                        parse_task.status = "indexed"
                    try:
                        await db.flush()
                    except Exception:
                        final_flush_failed = True
                        raise
            #正常退出 async with 时，SQLAlchemy 尝试 COMMIT
        except Exception as transaction_error:
            if final_flush_failed and vector_ids and milvus_service is not None:
                try: #asyncio.to_thread() 把一个同步函数交给工作线程执行，让事件循环在等待期间还能处理其他协程。
                    await asyncio.to_thread(milvus_service.delete_by_ids, vector_ids)
                except Exception as cleanup_error:
                    transaction_error.add_note(f"Milvus cleanup failed: {cleanup_error}")
            raise
        
        # async with db.begin() 正常退出时，会自动执行一次 flush()，再提交事务。
        if index_failure is not None:
            raise index_failure
        return document, chunks

    async def list_documents(
        self,
        db: AsyncSession,
        status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[dict]:
        #两列，先按document_id分组，第二列统计每组的id数量即切片数，最后subquery把统计查询包装起来，赋给 counts
        counts = (
            select(
            KnowledgeChunk.document_id,
            func.count(KnowledgeChunk.id).label("chunk_count"),
            ).group_by(KnowledgeChunk.document_id).subquery()
        )
        #COALESCE 是 SQL 的取默认值函数。 它从左到右检查参数，遇到第一个非 NULL 的值就返回。
        #.outerjoin左外连接（LEFT OUTER JOIN）。它让 MySQL 从文档表取出每一份政策，再去 counts 里找这份政策的切片数。
        stmt = (
            select(
                KnowledgeDocument,
                func.coalesce(counts.c.chunk_count,0).label("chunk_count"),#两列
            ).outerjoin(counts,KnowledgeDocument.document_id == counts.c.document_id) #配对规则
            .order_by(KnowledgeDocument.id.desc())
            .limit(limit) #限制这次查询最多返回多少份文档
            .offset(offset) #跳过多少条
        )
        #按状态筛选
        if status:
            stmt = stmt.where(KnowledgeDocument.status == status)
        result = await db.execute(stmt)
        return [
            {"document": document, "chunk_count": chunk_count}
            for document, chunk_count in result.all()
        ]

    #负责“把详情模型KnowledgeDocumentDetailResponse需要的字段所属的 ORM 对象查出来”
    #据文档编号，从 MySQL 查出一份知识库文档，以及它按原文顺序排列的全部切片。
    async def get_document_detail(
        self, db: AsyncSession, document_id: str
    ) -> tuple[KnowledgeDocument, list[KnowledgeChunk]] | None:
        document_stmt = select(KnowledgeDocument).where(
            KnowledgeDocument.document_id == document_id
        )
        document_result = await db.execute(document_stmt)
        document = document_result.scalar_one_or_none()

        if document is None:
            return None

        chunks_stmt = (
            select(KnowledgeChunk)
            .where(KnowledgeChunk.document_id == document_id)
            .order_by(KnowledgeChunk.chunk_index.asc()) #把查到的知识库切片按 chunk_index 从小到大排列
        )
        chunks_result = await db.execute(chunks_stmt)
        chunks = list(chunks_result.scalars().all())
        return document, chunks

    #`get_document_detail` 负责找回上次存下来的切片
    #`_index_chunks` 负责把这些切片写进 Milvus 和 Elasticsearch。
    #retry_index_document 把两者接起来，并把这次尝试的结果记回文档。
    async def retry_index_document(
        self,
        db: AsyncSession,
        document_id: str,
    ) -> tuple[KnowledgeDocument, list[KnowledgeChunk]] | None:
        detail = await self.get_document_detail(db,document_id)
        if detail is None:
            return None
        document, chunks = detail
        _validate_index_retry(document,chunks)
        document.status = "inactive"
        document.index_status = "indexing"
        document.index_error = None
        await db.flush()
        try:
            milvus_service = MilvusService()
            await _clear_old_vectors_for_retry(document_id,chunks,milvus_service)
            await _index_chunks(chunks,milvus_service)
        except Exception as exc:
            document.status = "inactive"
            document.index_status = "failed"
            document.index_error = str(exc)[:4000]
            await db.commit()
            raise
        document.status = "active"
        document.index_status = "active"
        await db.commit()
        await db.refresh(document)
        for chunk in chunks:
            await db.refresh(chunk)
        return document, chunks

    #输入查询，输出查询结果	,查询位置Milvus
    async def search(self, query: str, top_k: int = 5) -> list[dict]:
        embedding_service = EmbeddingService()
        milvus_service = MilvusService()

        query_embedding = await embedding_service.embed_query(query)
        #results = milvus_service.search(query_embedding, top_k=top_k)
        results = await asyncio.to_thread(
    milvus_service.search,
    query_embedding,
    top_k=top_k,
)
        logger.info(
            "Knowledge search completed | query=%s | top_k=%s | result_count=%s",
            query, top_k, len(results),
        )
        return results

    #在Elasticsearch查询
    async def bm25_search(self, query: str, top_k: int = 5) -> list[dict]:
        elasticsearch_service = ElasticsearchService()
        try:
            # 在这里等待 search_chunks()，把返回的列表存进 results
            results = await elasticsearch_service.search_chunks(query=query, top_k=top_k)
        finally:
            # 在这里等待服务关闭客户端
            await elasticsearch_service.close()

        # 在这里记录 query、top_k 和结果条数，再返回 results
        logger.info(
            "Knowledge search completed | query=%s | top_k=%s | result_count=%s",
            query, top_k, len(results),
        )
        return results
        
    async def hybrid_search(
        self,
        query: str,
        top_k: int = 5,
        vector_weight: float = 0.7,
    ) -> list[dict]:
        # 等待 self.search()，把命中列表存到 vector_results。
        vector_results = await self.search(query=query, top_k=top_k)
        # 等待 self.bm25_search()，把命中列表存到 bm25_results。
        bm25_results = await self.bm25_search(query=query, top_k=top_k)
        # 把两份列表和 vector_weight 交给上一轮的合并函数。
        results = _merge_hybrid_results(
            vector_results=vector_results,
            bm25_results=bm25_results,
            vector_weight=vector_weight
        )
        # 返回排序结果的前 top_k 条。
        return results[:top_k]