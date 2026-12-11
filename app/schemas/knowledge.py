from pydantic import BaseModel, Field
from datetime import datetime

#校验通过时，它返回一个可以用点号读取字段的请求对象。
class CreateKnowledgeDocumentRequest(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    content: str = Field(min_length=1)
    source_type: str = "manual"
    source_uri: str | None = None
    
    
#现在要让 HTTP 客户端也能看到“这次入库产生了哪些切片”
#一条已创建切片的响应模型 KnowledgeChunkResponse
class KnowledgeChunkResponse(BaseModel):
    chunk_id: str
    chunk_index: int
    heading_path: str | None
    content: str
    token_count: int | None
    milvus_vector_id: str | None
    
    
#文档响应模型
class KnowledgeDocumentResponse(BaseModel):
    document_id: str
    title: str
    source_type: str
    source_uri: str | None
    status: str
    index_status: str
    index_error: str | None
    version: int
    chunk_count: int
    created_at: datetime
    chunks: list[KnowledgeChunkResponse]
    
    
#把这项查询能力接到原项目的 GET /knowledge/documents/{document_id}
#详情响应模型 KnowledgeDocumentDetailResponse
class KnowledgeDocumentDetailResponse(KnowledgeDocumentResponse):
    content_hash: str | None
    updated_at: datetime
    

"""
如果明天重新打开项目，手里只有“欧盟消费者退货与退款政策”这个标题，怎样找到它的编号？
GET /knowledge/documents 来列出文档。
以下是这个接口的单条列表记录 KnowledgeDocumentListItem
"""
class KnowledgeDocumentListItem(BaseModel):
    document_id: str
    title: str
    source_type: str
    source_uri: str | None
    status: str
    index_status: str
    index_error: str | None
    version: int
    chunk_count: int
    created_at: datetime
    updated_at: datetime
    
    
#展示“这句话搜到了哪些政策切片”的请求模型
class KnowledgeSearchRequest(BaseModel):
    query: str = Field(min_length=1)
    top_k: int = Field(default=5, ge=1, le=20)
    
    
#表示一次向量搜索命中的一个政策切片
class KnowledgeSearchResult(BaseModel):
    chunk_id: str
    document_id: str
    heading_path: str | None
    content: str
    score: float
        

#用户问了什么，以及这次搜到了哪些切片
class KnowledgeSearchResponse(BaseModel):
    query: str
    results: list[KnowledgeSearchResult]
        
        
class KnowledgeBm25SearchRequest(KnowledgeSearchRequest):
    pass


class KnowledgeBm25SearchResult(KnowledgeSearchResult):
    pass


class KnowledgeBm25SearchResponse(BaseModel):
    query: str
    results: list[KnowledgeBm25SearchResult]
        
        
class KnowledgeHybridSearchRequest(KnowledgeSearchRequest):
    vector_weight: float = Field(default=0.7, ge=0, le=1)

    
#混合搜索的响应模型
class KnowledgeHybridSearchResult(KnowledgeSearchResult):
    vector_score: float
    bm25_score: float
    match_type: str


#混合搜索的响应模型
class KnowledgeHybridSearchResponse(BaseModel):
    query: str
    results: list[KnowledgeHybridSearchResult]
    
    
#流式问答的请求模型
class RagQueryRequest(BaseModel):
    query: str = Field(min_length=1)
    top_k: int = Field(default=5, ge=1, le=10)
    
    
#RagSource 描述一条政策来源。
class RagSource(BaseModel):
    chunk_id: str
    document_id: str
    heading_path: str | None
    content: str
    score: float
    rerank_score: float | None = None
    vector_score: float | None = None
    bm25_score: float | None = None
    match_type: str | None = None
    

#让普通问答的一次完整回答能装下问题、答案、来源列表和检索模式。
class RagAnswerResponse(BaseModel):
    query: str
    answer: str
    sources: list[RagSource]
    retrieval_mode: str | None = None