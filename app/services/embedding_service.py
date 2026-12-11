from langchain_community.embeddings import DashScopeEmbeddings
#DashScope 是阿里云百炼的模型 API 服务

from app.core.config import settings

class EmbeddingService:
    def __init__(self) -> None:
        self.embeddings = DashScopeEmbeddings(
            model = settings.embedding_model,
            dashscope_api_key = settings.dashscope_api_key,
        )
    #传入的是一个标题下的所有chunk.content的列表
    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return await self.embeddings.aembed_documents(texts)
        
    async def embed_query(self, text:str) -> list[float]:
        return await self.embeddings.aembed_query(text)