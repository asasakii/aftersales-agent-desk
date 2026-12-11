import argparse #解析命令行参数的模块 argparse.ArgumentParser().parse_args() 读取命令行
import asyncio #`asyncio.run(main())` 运行入口协程
import csv #`csv` 是读写表格文本的模块，`csv.DictWriter(...)` 用字典写一行
import json
from pathlib import Path

import httpx

SEARCH_PATHS = {
    "vector": "/api/v1/knowledge/search",
    "bm25": "/api/v1/knowledge/bm25-search",
    "hybrid": "/api/v1/knowledge/hybrid-search",
    "rag": "/api/v1/knowledge/rag",
}

def matched_keywords(
    results: list[dict],
    expected_keywords: list[str],
    top_k: int,
) -> list[str]:
    """返回检索结果前 top_k 条正文中出现过的预期关键词。"""

    # results 已按检索排名排列。[:top_k] 只取最前面的 top_k 条。
    # 例如 top_k=3 时，检查第 1、2、3 名。如果实际只有 2 条，就检查这 2 条。
    #
    # item.get("content") 读取每条结果的正文。正文缺失、为 None 或空字符串时，
    # 用 "" 代替。str(...) 确保交给 join() 的每一项都是字符串。
    #
    # 用换行连接各段正文，再统一转小写，方便做不区分英文大小写的匹配。
    content = "\n".join(
        str(item.get("content") or "")
        for item in results[:top_k]
    ).lower()

    # 逐个检查 expected_keywords。把关键词也转小写，再用 in 做子串匹配。
    # 例如正文里写的是 "Refund"，预期词 "refund" 也能匹配到。
    # 返回时保留关键词原来的写法和顺序。
    return [
        keyword
        for keyword in expected_keywords
        if keyword.lower() in content
    ]


def is_hit(
    results: list[dict],
    expected_keywords: list[str],
    top_k: int,
    min_match: int = 2,
) -> bool:
    """判断前 top_k 条结果累计命中的关键词数是否达到要求。"""

    # 拿到前 top_k 条结果实际命中的关键词列表。
    matched = matched_keywords(results, expected_keywords, top_k)

    # 默认至少命中 2 个关键词。如果题目只设了 1 个预期词，
    # min(2, 1) 就会把门槛降为 1，这样命中唯一的预期词即可通过。
    required = min(min_match, len(expected_keywords))

    # 比较的是命中的预期关键词数量。
    # 一个词在正文里出现多次，仍只对应 expected_keywords 中的那一项。
    return len(matched) >= required


def first_hit_rank(
    results: list[dict],
    expected_keywords: list[str],
    max_k: int = 5,
) -> int | None:
    """返回累计达到命中门槛的最小 k，前 max_k 条都未达标时返回 None。"""

    # range 的结束值不包含在内，所以用 max_k + 1。
    # 默认依次检查前 1 条、前 2 条、……、前 5 条。
    for k in range(1, max_k + 1):
        # 每次都重新检查「前 k 条」的正文。
        # 例如第 1 条含「个人原因」，第 2 条含「买家承担」，
        # 那么只看前 1 条时未达标，合起来看前 2 条时达标，返回 2。
        if is_hit(results, expected_keywords, top_k=k):
            return k

    # 检查完所有候选范围，关键词数量仍未达到门槛。
    return None


def summarize_ranks(ranks: list[int | None]) -> dict[str, float]:
    """把每道题的首次命中排名汇总成 Hit@1、Hit@3、Hit@5 和 MRR@5。"""

    # ranks 中每个元素对应一道题。
    # 例如 [1, 3, None] 表示第一题看第 1 条就达标，
    # 第二题看到前 3 条才达标，第三题在评测范围内未命中。
    if not ranks:
        # 没有题目就无法计算平均分，也会在后面除以 0。
        raise ValueError("At least one evaluation case is required")

    # 总题数包含未命中的题目。下面所有指标都用总题数作分母。
    total = len(ranks)
    scores = {}

    for k in (1, 3, 5):
        # 对每道在前 k 条内达标的题计 1 分，再相加得到命中题数。
        # 先判断 rank is not None。未命中的题会跳过 rank <= k，
        # 因此不会拿 None 和整数比较。
        hits = sum(1 for rank in ranks if rank is not None and rank <= k)

        # 例如 k=3 时，f"hit@{k}" 得到字典键 "hit@3"。
        # 若 3 道题有 2 道命中，这里保存 2 / 3。
        scores[f"hit@{k}"] = hits / total

    # 倒数排名给越早达标的题越高的分。第 1 名得 1 分，
    # 第 2 名得 1/2 分，第 3 名得 1/3 分。
    # None 跳过求和，相当于得 0 分，但这道题仍计入总题数。
    reciprocal_sum = sum(1 / rank for rank in ranks if rank is not None)

    # 当前调用方用 max_k=5 计算排名，因此这里平均的是前 5 条范围内的倒数排名。
    scores["mrr@5"] = reciprocal_sum / total
    return scores


async def evaluate_mode(
    client: httpx.AsyncClient,
    cases: list[dict],
    mode: str,
    *,
    vector_weight: float = 0.7,
) -> tuple[dict[str, float], list[dict]]:
    if mode not in SEARCH_PATHS:
        raise ValueError(f"Unknown retrieval mode: {mode}")

    path = SEARCH_PATHS[mode]
    details = []

    for case in cases:
        question = case["question"]
        keywords = case["expected_keywords"]
        payload = {"query": question, "top_k": 5}
        if mode == "hybrid":
            payload["vector_weight"] = vector_weight

        response = await client.post(path, json=payload)
        response.raise_for_status()
        
        data = response.json()["data"]
        result_key = "sources" if mode == "rag" else "results"
        results = data[result_key]

        detail = {
            "question": question,
            "first_hit_rank": first_hit_rank(results, keywords, max_k=5),
            "matched_keywords": matched_keywords(results, keywords, top_k=5),
        }

        if mode == "rag":
            detail["answer"] = data["answer"]
            detail["sources"] = results
            detail["retrieval_mode"] = data.get("retrieval_mode")

        details.append(detail)

    ranks = [item["first_hit_rank"] for item in details]
    return summarize_ranks(ranks), details


async def evaluate_vector(
    client: httpx.AsyncClient,
    cases: list[dict],
) -> tuple[dict[str, float], list[dict]]:
    return await evaluate_mode(client, cases, mode="vector")


"""
async def evaluate_vector(
    client: httpx.AsyncClient,
    cases: list[dict],
) -> tuple[dict[str, float], list[dict]]:
    逐题调用向量检索接口，返回整批得分和每道题的评测明细。

    # 每处理完一道题，就往这里追加一份明细。
    details = []

    for case in cases:
        # question 是要发给检索接口的问题。
        # expected_keywords 是评测时用来判断命中的预期词，留在本地评分。
        question = case["question"]
        keywords = case["expected_keywords"]

        # 调用项目的向量检索接口，要求最多返回 5 条政策片段。
        # 路径以 "/" 开头，由 client 已配置的 base_url 提供服务器地址。
        # await 等服务器返回这一题的结果，循环再继续处理下一题。
        response = await client.post(
            "/api/v1/knowledge/search",
            json={"query": question, "top_k": 5},
        )

        # 如果接口返回失败状态，抛出 HTTPX 异常并中止本次评测。
        # 这样接口调用失败就不会被计成一题「检索未命中」。
        response.raise_for_status()

        # response.json() 把响应正文转成 Python 对象。
        # 顺着项目响应的 data → results 取到按检索排名排列的片段列表。
        results = response.json()["data"]["results"]

        # 依次检查前 1 条、前 2 条，直到前 5 条。
        # 返回累计达到关键词门槛的最小 k，始终未达标则返回 None。
        rank = first_hit_rank(results, keywords, max_k=5)

        details.append({
            "question": question,
            "first_hit_rank": rank,
            # 查看完整的前 5 条命中了哪些词，便于分析为什么达标或差了哪些词。
            "matched_keywords": matched_keywords(results, keywords, top_k=5),
        })

    # 所有题处理完后，只抽取排名交给统计函数。
    # 例如三条明细的排名分别是 1、3 和 None，就得到 [1, 3, None]。
    ranks = [item["first_hit_rank"] for item in details]

    # 返回一个二元组。第一项用于比较检索方案，第二项用于逐题排查。
    return summarize_ranks(ranks), details
"""

EVAL_DIR = Path("app/data/eval")
SUMMARY_FIELDS = ("mode", "total", "hit@1", "hit@3", "hit@5", "mrr@5")

#把检索评测做成一个可以从终端重复运行的脚本
async def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate policy retrieval")
    parser.add_argument("--modes", default="vector,bm25,hybrid,rag")
    parser.add_argument("--vector-weight", type=float, default=0.7)
    parser.add_argument("--expected-doc", action="append", default=[])
    parser.add_argument("--output-dir", type=Path, default=EVAL_DIR)
    args = parser.parse_args()

    modes = [mode.strip() for mode in args.modes.split(",") if mode.strip()]
    if not modes or any(mode not in SEARCH_PATHS for mode in modes):
        parser.error("--modes must contain vector, bm25, hybrid, or rag")

    dataset_path = EVAL_DIR / "rag_eval_dataset.json"
    cases = json.loads(dataset_path.read_text(encoding="utf-8"))
    selected_docs = set(args.expected_doc)
    if selected_docs:
        cases = [
            case for case in cases
            if case["expected_doc"] in selected_docs
        ]
    if not cases:
        parser.error("No evaluation cases matched --expected-doc")

    summary_rows = []
    detail_rows = []
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:8000", timeout=90
    ) as client:
        for mode in modes:
            scores, details = await evaluate_mode(
                client, cases, mode=mode, vector_weight=args.vector_weight
            )
            summary_rows.append({"mode": mode, "total": len(cases), **scores})
            detail_rows.extend({"mode": mode, **item} for item in details)
            print(mode, scores)

    output_dir = args.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    summary_path = output_dir / "rag_eval_summary.csv"

    with summary_path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=SUMMARY_FIELDS)
        writer.writeheader()
        writer.writerows(summary_rows)

    details_path = output_dir / "rag_eval_details.json"
    details_path.write_text(
        json.dumps(detail_rows, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print("Summary:", summary_path)
    print("Details:", details_path)


if __name__ == "__main__":
    asyncio.run(main())