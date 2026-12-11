import asyncio
import json
from math import isfinite
from pathlib import Path
from statistics import fmean

from openai import AsyncOpenAI
#AsyncOpenAI(base_url=settings.llm_base_url, api_key=settings.llm_api_key) 
#用项目配置连接 DeepSeek 的兼容接口
from ragas.llms import llm_factory

#llm_factory(settings.chat_model, client=client) 把客户端和模型名组装成评审器可调用的模型对象

#Faithfulness(llm=judge) 创建一个使用指定评审模型的评分器
#ContextPrecision(llm=judge) 创建一个用指定模型评估片段排序的评分器
#ContextRecall(llm=judge) 创建一个评估信息覆盖情况的评分器
from ragas.metrics.collections import (
    AnswerRelevancy,
    #`AnswerRelevancy` 是 Ragas 的评分类，`AnswerRelevancy(llm=judge, embeddings=embeddings)` 把评审模型和嵌入服务接在一起
    ContextPrecision,
    ContextRecall,
    Faithfulness,
)

from app.core.config import settings

from ragas.embeddings.base import BaseRagasEmbedding


from app.services.embedding_service import EmbeddingService


#Ragas 和已有的 EmbeddingService 之间的适配器
class DashScopeRagasEmbedding(BaseRagasEmbedding):
    def __init__(self) -> None:
        super().__init__()
        self.service = EmbeddingService()

    # 同步处理一条，直接获得向量
    def embed_text(self, text: str) -> list[float]:
        return self.service.embeddings.embed_query(text)

    # 在 async def 里异步处理一条，await 后获得向量
    async def aembed_text(self, text: str) -> list[float]:
        return await self.service.embed_query(text)

    # 在 async def 里异步处理多条，await 后获得一组向量
    async def aembed_texts(self, texts: list[str]) -> list[list[float]]:
        return await self.service.embed_documents(texts)


def _build_judge(client: AsyncOpenAI):
    return llm_factory(
        settings.chat_model,
        client=client,
        temperature=0.0,
        max_tokens=2048,
        extra_body={"thinking": {"type": "disabled"}},
    )


async def score_answer_relevancy(row: dict) -> float:
    async with AsyncOpenAI(
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        timeout=90.0,
    ) as client:
        #Answer Relevancy 看「答得是否切题」
        scorer = AnswerRelevancy(
            llm=_build_judge(client),
            embeddings=DashScopeRagasEmbedding(),
        )
        result = await scorer.ascore(
            user_input=row["user_input"],
            response=row["response"],
        )

    return float(result.value)

#答复里的说法，能不能从这次检索到的资料中得到支持？
async def score_faithfulness(row: dict) -> float:
    async with AsyncOpenAI(
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        timeout=90.0,
    ) as client:
        judge = _build_judge(client)
        scorer = Faithfulness(llm=judge)
        result = await scorer.ascore(
            user_input=row["user_input"],
            response=row["response"],
            retrieved_contexts=row["retrieved_contexts"],
        )

    return float(result.value)

async def score_context(row: dict) -> dict[str, float]:
    inputs = {
        "user_input": row["user_input"],
        "retrieved_contexts": row["retrieved_contexts"],
        "reference": row["reference"],
    }

    async with AsyncOpenAI(
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        timeout=90.0,
    ) as client:
        judge = _build_judge(client)
        precision = await ContextPrecision(llm=judge).ascore(**inputs)
        recall = await ContextRecall(llm=judge).ascore(**inputs)

    return {
        #上下文精确率（Context Precision）看「有用的资料有没有排在前面」
        "context_precision": float(precision.value),
        #上下文召回率（Context Recall）看「答对这道题需要的资料找齐了没有」
        "context_recall": float(recall.value),
    }


#把题集里的参考答案和系统实际跑出来的结果，拼成 Ragas 能读取的评测数据
#cases是事先准备的题集，里面有问题和参考答案
#details是评测脚本实跑后产生的明细
def build_ragas_rows(cases: list[dict], details: list[dict]) -> list[dict]:
    references = {
        case["question"]: case["reference"]
        for case in cases
    }
    rows = []

    for detail in details:
        if detail["mode"] != "rag":
            continue

        question = detail["question"]
        if question not in references:
            raise ValueError(f"Missing reference for question: {question}")

        contexts = [
            source["content"]
            for source in detail["sources"]
            if source.get("content")
        ]

        rows.append({
            "user_input": question,
            "response": detail["answer"], # 系统实际答了什么
            "retrieved_contexts": contexts, # 系统当时找到了哪些资料
            "reference": references[question], # 题集里写的参考答案
        })

    return rows
    
    
    
METRIC_NAMES = (
    "faithfulness",
    "context_precision",
    "context_recall",
    "answer_relevancy",
)

#把写好的单题评分函数串成一次批量 Ragas 评测
async def evaluate_ragas_rows(rows: list[dict]) -> dict:
    if not rows:
        raise ValueError("At least one Ragas row is required")

    details = []
    for index, row in enumerate(rows, start=1):
        question = row["user_input"]
        print(f"[{index}/{len(rows)}] Scoring: {question}", flush=True)

        faithfulness = await score_faithfulness(row)
        context_scores = await score_context(row)
        relevancy = await score_answer_relevancy(row)

        scores = {
            "faithfulness": faithfulness,
            **context_scores,
            "answer_relevancy": relevancy,
        }
        for metric in METRIC_NAMES:
            if not isfinite(scores[metric]):
                raise ValueError(f"Non-finite {metric} score for: {question}")

        details.append({"question": question, **scores})

    averages = {
        metric: fmean(item[metric] for item in details)
        for metric in METRIC_NAMES
    }
    return {"total": len(details), "averages": averages, "details": details}


async def main() -> None:
    folder = Path("app/data/eval")
    cases = json.loads(
        (folder / "rag_eval_dataset.json").read_text(encoding="utf-8")
    )
    details = json.loads(
        (folder / "rag_eval_details.json").read_text(encoding="utf-8")
    )

    rows = build_ragas_rows(cases, details)
    report = await evaluate_ragas_rows(rows)
    report["judge_model"] = settings.chat_model
    report["embedding_model"] = settings.embedding_model

    output = folder / "ragas_report.json"
    output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8",
    )

    for metric, score in report["averages"].items():
        print(f"{metric}: {score:.4f}")
    print("Report:", output)


if __name__ == "__main__":
    asyncio.run(main())