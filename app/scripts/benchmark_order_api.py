import asyncio
from math import ceil
from time import perf_counter

import httpx


BASE_URL = "http://127.0.0.1:8000"
ORDER_NO = "ORDER1072"
TOTAL = 40
CONCURRENCY_LEVELS = (1, 5, 10, 20)


async def request_order(client: httpx.AsyncClient) -> float:
    started_at = perf_counter()

    response = await client.get(f"/api/v1/orders/{ORDER_NO}")
    response.raise_for_status()

    payload = response.json()
    data = payload.get("data")
    if (
        payload.get("code") != 0
        or not isinstance(data, dict)
        or data.get("order_no") != ORDER_NO
    ):
        raise ValueError(f"Unexpected order response for {ORDER_NO}")

    return perf_counter() - started_at


async def run_batch(client: httpx.AsyncClient, concurrency: int) -> int:
    limiter = asyncio.Semaphore(concurrency)

    async def run_one() -> float:
        async with limiter:
            return await request_order(client)

    started_at = perf_counter()
    results = await asyncio.gather(
        *(run_one() for _ in range(TOTAL)),
        return_exceptions=True,
    )
    elapsed = perf_counter() - started_at

    latencies = sorted(result for result in results if isinstance(result, float))
    failures = [result for result in results if isinstance(result, BaseException)]
    success_count = len(latencies)
    p95 = (
        f"{latencies[ceil(0.95 * success_count) - 1] * 1000:.1f} ms"
        if latencies
        else "n/a"
    )

    print(
        f"concurrency={concurrency:2d}  success={success_count}/{TOTAL}"
        f"  errors={len(failures)}  qps={success_count / elapsed:.1f}  p95={p95}"
    )
    if failures:
        print(f"  first error: {type(failures[0]).__name__}: {failures[0]}")

    return len(failures)


async def main() -> None:
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=5.0) as client:
        await request_order(client)  # 预热一次，同时确认接口和样例订单可用

        total_errors = 0
        for concurrency in CONCURRENCY_LEVELS:
            total_errors += await run_batch(client, concurrency)

    assert total_errors == 0, f"{total_errors} requests failed"
    print("PASS: all four order API load levels completed without errors")

"""
#concurrency 是脚本允许同时在途的请求上限
#qps 是成功请求数 ÷ 整批耗时
concurrency= 1  success=40/40  errors=0  qps=359.0  p95= 3.7 ms  # 串行基线，四档中单次请求延迟最低。
concurrency= 5  success=40/40  errors=0  qps=883.1  p95= 7.5 ms  # 本次吞吐量最高，约为串行的 2.46 倍，P95 从 3.7 ms 升到 7.5 ms。
concurrency=10  success=40/40  errors=0  qps=692.4  p95=17.6 ms  # 相比并发 5，吞吐量下降约 22%，P95 升至约 2.35 倍。
concurrency=20  success=40/40  errors=0  qps=399.4  p95=85.5 ms  # 仍然全部成功，但吞吐量降至峰值的约 45%，P95 升至约 11.4 倍。
"""
if __name__ == "__main__":
    asyncio.run(main())