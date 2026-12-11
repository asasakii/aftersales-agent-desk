import asyncio
from collections import Counter
from statistics import median
from time import perf_counter

import httpx

"""压测脚本"""
BASE_URL = "http://127.0.0.1:8000"
RAG_PATH = "/api/v1/knowledge/rag"
CONCURRENCY_LEVELS = (1, 2, 4, 8)
QUESTIONS = (
    "美国市场普通商品多久可以申请退货？",
    "PayPal退款多久能到账？",
    "英国市场普通商品的退货期限是多久？",
    "欧盟地区无理由退货期限是多久？",
    "日本市场商品包装破损但本体完好，可以退货吗？",
    "信用卡退款通常多久能到账？",
    "信用卡拒付后还能重复退款吗？",
    "澳大利亚市场普通商品有哪些退货条件？",
)


async def request_answer(client: httpx.AsyncClient, question: str) -> float:
    start = perf_counter()
    response = await client.post(RAG_PATH, json={"query": question, "top_k": 5})
    response.raise_for_status()
    payload = response.json()
    data = payload.get("data")
    if (
        payload.get("code") != 0
        or not isinstance(data, dict)
        or not isinstance(data.get("answer"), str)
        or not data["answer"].strip()
    ):
        raise ValueError("RAG response did not contain an answer")
    return perf_counter() - start


def describe_error(error: BaseException) -> str:
    if isinstance(error, httpx.HTTPStatusError):
        return f"HTTP {error.response.status_code}"
    return type(error).__name__


async def run_batch(client: httpx.AsyncClient, concurrency: int) -> bool:
    limiter = asyncio.Semaphore(concurrency)

    async def run_one(question: str) -> float:
        async with limiter:
            return await request_answer(client, question)

    start = perf_counter()
    results = await asyncio.gather(
        *(run_one(question) for question in QUESTIONS),
        return_exceptions=True,
    )
    elapsed = perf_counter() - start
    latencies = [result for result in results if isinstance(result, float)]
    failures = Counter(
        describe_error(result) for result in results if isinstance(result, BaseException)
    )
    latency_summary = (
        f"median={median(latencies):.2f}s  max={max(latencies):.2f}s"
        if latencies
        else "median=n/a  max=n/a"
    )
    print(
        f"concurrency={concurrency}  success={len(latencies)}/{len(QUESTIONS)}  "
        f"qps={len(latencies) / elapsed:.2f}  {latency_summary}  errors={dict(failures)}",
        flush=True,
    )
    return not failures


async def main() -> int:
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=60.0) as client:
        try:
            await request_answer(client, QUESTIONS[0])
        except (httpx.HTTPError, ValueError) as error:
            print(f"STOP: warm-up failed ({describe_error(error)})")
            return 1

        for concurrency in CONCURRENCY_LEVELS:
            if not await run_batch(client, concurrency):
                print("STOP: failures observed; higher load levels skipped")
                return 1

    print("PASS: all four RAG load levels completed")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
