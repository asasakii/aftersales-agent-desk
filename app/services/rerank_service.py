import httpx
from app.core.config import settings

class RerankService:
    #重排用到的方法
    #取出俩字段生成字符串
    def _build_document_text(self, item: dict) -> str:
        heading_path = item.get("heading_path") or "未分类"
        content = item.get("content") or ""
        return f"标题路径：{heading_path}\n内容：{content}"
        
    #生成请求体
    #组装的是发给百炼重排接口的请求字典
    def _build_rerank_payload(
        self, query: str, candidates: list[dict], top_n: int
    ) -> dict:
        documents = []
        for item in candidates:
            text = self._build_document_text(item)
            documents.append({"text": text})

        return {
            "model": settings.rerank_model,
            "input": {
                "query": {"text": query},
                "documents": documents,
            },
            "parameters": {
                "top_n": min(top_n, len(candidates)),
                "return_document": False, #是否让响应带回候选文档原文
                #告诉重排模型按什么目标判断相关性。
                "instruct": "Given a customer service query, retrieve relevant passages that answer the query.",
            },
        }

    #data记录了候选中的索引以及重排分数
    #响应解析
    def _parse_rerank_results(self, candidates: list[dict], data: dict) -> list[dict]:
        output = data.get("output", {})
        results = output.get("results", [])
        reranked = []
        for result in results:
            index = result["index"] #取出按分数排序后的索引，索引位置即在candidates的位置
            item = dict(candidates[index])
            item["rerank_score"] = float(result.get("relevance_score") or 0)
            reranked.append(item)
        return reranked
        #ranked是在candidates加上了rerank_score的键，然后按分数排序后的字典列表

    #先调用_build_rerank_payload生成请求体，最后调用_parse_rerank_results
    async def rerank(self, query: str, documents: list[dict], top_n: int) -> list[dict]:
        if not documents:
            return []
        candidates = documents[:100] #决定最多送多少条给模型比较
        payload = self._build_rerank_payload(query, candidates, top_n) #组装请求体
        headers = {
            "Authorization": f"Bearer {settings.dashscope_api_key}",
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(timeout=50) as client:
            response = await client.post(
                settings.dashscope_rerank_url,
                headers=headers,
                json=payload,
            )
        if response.status_code >= 400:
            raise RuntimeError(f"DashScope rerank failed: status_code={response.status_code}")
        data = response.json()
        return self._parse_rerank_results(candidates, data)