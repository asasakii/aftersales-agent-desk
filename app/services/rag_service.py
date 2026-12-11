from langchain_core.prompts import ChatPromptTemplate
from langchain_core.output_parsers import StrOutputParser #`StrOutputParser().invoke("签收后30天内")` 返回这个字符串。接在模型后面时，它从模型消息中提取正文。
from app.core.llm import create_chat_model
from app.core.config import settings

import json
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.request_context import get_trace_id
from app.models.rag_log import RagLog

from app.services.knowledge_service import KnowledgeService

from app.services.rerank_service import RerankService

class RagService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.knowledge_service = KnowledgeService()
        self.prompt = ChatPromptTemplate.from_messages(
            [
                (
                    "system",
                    "你是跨境电商售后客服 Agent。"
                    "请只基于提供的知识库上下文回答用户问题。"
                    "如果上下文不足以回答，请明确说明需要进一步确认，不要编造政策。"
                    "回答要简洁、礼貌、可执行。",
                ),
                (
                    "human",
                    "用户问题：{query}\n\n"
                    "知识库上下文：\n{context}\n\n"
                    "请给出客服回复。",
                )
            ]
        )
        self.llm = create_chat_model() #创建客户端
        self.chain = self.prompt | self.llm | StrOutputParser() #在这里，`A | B` 表示把 A 的输出交给 B，并返回一个可调用的处理流程
        

    def _build_context(self, results: list[dict]) -> str:
        if not results:
            return "暂无可用知识库内容"

        blocks: list[str] = []
        for index, item in enumerate(results, start=1):#从 1 开始编号
            heading = item.get("heading_path") or "未分类"
            content = item.get("content") or ""
            score = item.get("score")

            block = (
                f"来源{index}\n"
                f"标题路径：{heading}\n"
                f"相关分数：{score}\n"
                f"内容：{content}\n"
            )
            blocks.append(block)

        return "\n\n".join(blocks)
        

    def _build_rerank_meta(self, status: str, error: str | None = None) -> dict:
        enabled = settings.rag_rerank_enabled
        model_name = None
        if enabled:
            model_name = settings.rerank_model

        return {
            "rerank_enabled": enabled,
            "rerank_model": model_name,
            "rerank_status": status,
            "rerank_error": error,
        }
        
    async def _rerank_sources(
        self, query: str, candidates: list[dict], top_k: int
    ) -> tuple[list[dict], dict]:
        if not settings.rag_rerank_enabled: #不重排
            return candidates[:top_k], self._build_rerank_meta("disabled")

        try:
            ranked = await RerankService().rerank(
                query=query,
                documents=candidates,
                top_n=top_k,
            )
        except Exception as exc:
            meta = self._build_rerank_meta("failed_fallback", error=str(exc))
            return candidates[:top_k], meta
        #ranked是重排后添加重排分数的candidates
        return ranked, self._build_rerank_meta("success")
    
    async def _save_log(
        self,
        query: str,
        top_k: int,
        sources: list[dict],
        answer: str | None,
        status: str = "success",
        rerank_meta: dict | None = None,
        retrieval_mode: str | None = None,
        error_message: str | None = None,
    ) -> RagLog:
        rerank_meta = rerank_meta or self._build_rerank_meta("disabled")

        rag_log = RagLog(
            trace_id=get_trace_id(),
            query=query,
            answer=answer,
            sources_json=json.dumps(sources, ensure_ascii=False),
            top_k=top_k,
            model_name=settings.chat_model,
            retrival_mode=retrieval_mode or settings.rag_retrieval_mode,
            status=status,
            error_message=error_message,
            rerank_enabled=rerank_meta["rerank_enabled"],
            rerank_model=rerank_meta["rerank_model"],
            rerank_status=rerank_meta["rerank_status"],
            rerank_error=rerank_meta["rerank_error"],
        )

        self.db.add(rag_log)
        await self.db.commit()
        await self.db.refresh(rag_log)
        return rag_log

    #流式问答 来源已经写进日志，模型随后才答完，怎样把答案补回同一条记录
    async def _update_log_answer(
        self,
        rag_log: RagLog,
        answer: str | None,
        status: str = "success",
        error_message: str | None = None,
    ) -> None:
        rag_log.answer = answer
        rag_log.status = status
        rag_log.error_message = error_message
        await self.db.commit()

    async def answer(self, query: str, top_k: int = 5) -> dict:
        retrieval_mode = "vector"
        if settings.rag_retrieval_mode.lower() == "hybrid":
            retrieval_mode = "hybrid"
        sources: list[dict] = []
        rerank_meta = self._build_rerank_meta("not_run") #初始状态，假如检索本身就失败了，失败日志仍有值可以记录，也能说明程序还没走到重排。
        retrieval_top_n = max(settings.rag_retrieval_top_n, top_k)
        try:
            if retrieval_mode == "hybrid":
                # 调用 self.knowledge_service.hybrid_search()，
                candidates = await self.knowledge_service.hybrid_search(query=query, top_k=retrieval_top_n, vector_weight=settings.hybrid_vector_weight)
                # 把等待到的列表赋给 sources。
            else:
                candidates = await self.knowledge_service.search(
                    query=query, top_k=retrieval_top_n
                )
            sources, rerank_meta = await self._rerank_sources(query, candidates, top_k)
            context = self._build_context(sources)
            answer = await self.chain.ainvoke({"query": query, "context": context})
        except Exception as exc:
            # 保存失败记录，随后重新抛出异常
            try:
                await self._save_log(
                    query=query,
                    top_k=top_k,
                    sources=sources,
                    answer=None,
                    status="failed",
                    retrieval_mode=retrieval_mode,
                    error_message=str(exc),
                    rerank_meta=rerank_meta,
                )
            except Exception as log_error:
                exc.add_note(f"Failed to save RAG log: {log_error}")
            raise

        # 保存成功记录
        await self._save_log(
            query=query,
            top_k=top_k,
            sources=sources,
            answer=answer,
            status="success",
            retrieval_mode=retrieval_mode,
            rerank_meta=rerank_meta,
        )
        
        return {
            "query": query,
            "answer": answer,
            "sources": sources,
            "retrieval_mode": retrieval_mode,
        }
        
    #流式回答，一句一句回   stream_answer() 是异步生成器
    async def stream_answer(self, query: str, top_k: int = 5):
        retrieval_top_n = max(settings.rag_retrieval_top_n, top_k)
        
        sources: list[dict] = []
        try:
            # 已有的检索与重排
            sources = await self.knowledge_service.search(
                query=query,
                top_k=retrieval_top_n,
            )
            sources, rerank_meta = await self._rerank_sources(
                query=query,
                candidates=sources,
                top_k=top_k,
            )
            context = self._build_context(sources)
            # 在这里尝试保存来源日志，并接住返回的对象
            rag_log = await self._save_log(
                query=query,
                top_k=top_k,
                sources=sources,
                answer=None,
                status="success",
                rerank_meta=rerank_meta,
                retrieval_mode=settings.rag_retrieval_mode,
            )
                
        except Exception as exc: #用户刚问“运费谁出？”，向量检索就报错了。怎样让这次提问在日志里留下记录？
            await self._save_log(
                query=query,
                top_k=top_k,
                sources=sources,
                answer=None,
                status="failed",
                rerank_meta=self._build_rerank_meta("disabled"),
                retrieval_mode=settings.rag_retrieval_mode,
                error_message=str(exc),
            )
            raise
        yield {
            "type": "sources",
            "sources": sources,
            "retrieval_mode": settings.rag_retrieval_mode,
        }

        answer_parts: list[str] = []
        model_input = {"query":query,"context":context}
        #self.chain.astream(model_input) 返回的是异步迭代器。模型会陆续发来文本片段，取下一段时可能需要等网络，所以要用 async for

        try:
            async for chunk in self.chain.astream(model_input): #启动你已经建好的 LangChain 链的流式读取
                if chunk:
                    answer_parts.append(chunk)
                    yield {"type":"token", "content":chunk}
                    
            #回写日志移进try，让已有的失败分支也能处理回写异常
            final_answer = "".join(answer_parts)
            if rag_log is not None:
                await self._update_log_answer(
                    rag_log = rag_log,
                    answer = final_answer,
                    status = "success",
                )
        except Exception as exc:
            #来源日志已经建好，模型说出半句话，随后连接中断。
            #用户已经看到的半句话要留在原日志里，日志状态要改成 "failed"，调用者也要能收到这次异常。
            partial_answer = "".join(answer_parts) or None
            await self._update_log_answer(
                rag_log=rag_log,
                answer=partial_answer,
                status="failed",
                error_message=str(exc),
            )
            raise

        #先写回，再发 done  
        yield {"type": "done"}
        