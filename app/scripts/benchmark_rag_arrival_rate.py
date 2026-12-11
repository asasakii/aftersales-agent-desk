import argparse
import asyncio
from collections import Counter
import json
from math import ceil
from pathlib import Path
from time import perf_counter

import httpx

from app.scripts.benchmark_rag_api import BASE_URL, describe_error, request_answer


DATASET_PATH = Path(__file__).resolve().parents[1] / "data" / "eval" / "rag_eval_dataset.json"
INTERVAL_SECONDS = 0.5


async def run_arrivals(
    client: httpx.AsyncClient,
    questions: list[str],
    total: int,
    interval: float,
) -> bool:
    async def send_one(question: str, scheduled_at: float) -> tuple[float, float | str]:
        launch_delay = perf_counter() - scheduled_at
        try:
            async with asyncio.timeout(60):
                latency = await request_answer(client, question)
        except (httpx.HTTPError, ValueError, TimeoutError) as error:
            return launch_delay, describe_error(error)
        return launch_delay, latency

    tasks = []
    started_at = perf_counter()
    for index in range(total):
        scheduled_at = started_at + index * interval
        await asyncio.sleep(max(0, scheduled_at - perf_counter()))
        question = questions[index % len(questions)]
        tasks.append(asyncio.create_task(send_one(question, scheduled_at)))

    await asyncio.sleep(max(0, started_at + total * interval - perf_counter()))
    pending = sum(not task.done() for task in tasks)
    drain_started = perf_counter()
    results = await asyncio.gather(*tasks)
    drain_seconds = perf_counter() - drain_started

    print(f"planned={total} launched={len(tasks)} pending_at_window_end={pending} "
          f"drain={drain_seconds:.2f}s launch_delay_max={max(delay for delay, _ in results):.3f}s")

    errors = Counter()
    midpoint = len(results) // 2
    for label, group in (("first_half", results[:midpoint]), ("second_half", results[midpoint:])):
        latencies = sorted(result for _, result in group if isinstance(result, float))
        group_errors = Counter(result for _, result in group if isinstance(result, str))
        errors.update(group_errors)
        p95 = f"{latencies[ceil(0.95 * len(latencies)) - 1]:.2f}s" if latencies else "n/a"
        print(f"{label}: success={len(latencies)}/{len(group)} p95={p95} errors={dict(group_errors)}")

    return not errors


async def main() -> int:
    parser = argparse.ArgumentParser(description="Send RAG questions at two requests per second.")
    parser.add_argument("--requests", type=int, default=240)
    args = parser.parse_args()
    if args.requests < 2:
        parser.error("--requests must be at least 2")

    cases = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    questions = [case["question"] for case in cases]
    async with httpx.AsyncClient(
        base_url=BASE_URL,
        timeout=60.0,
        limits=httpx.Limits(max_connections=None),
    ) as client:
        try:
            await request_answer(client, questions[0])
        except (httpx.HTTPError, ValueError) as error:
            print(f"STOP: warm-up failed ({describe_error(error)})")
            return 1

        if not await run_arrivals(client, questions, args.requests, INTERVAL_SECONDS):
            print("FAIL: the arrival-rate run had request errors")
            return 1

    print("PASS: all scheduled RAG requests completed")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
