from uuid import uuid4
import argparse
import httpx
import json
from pathlib import Path



#一条 Agent 测试用例的自动验收
"""
为这条用例生成一个新的 session_id
  → 用这个编号发送第 1 句，让 Agent 处理 ORDER1005 的查单请求
  → 用同一个编号发送第 2 句，让 Agent 有机会找回上一轮的订单
  → 检查最后一轮的 intent、order_no、memory_used
  → 检查 actions 里有没有 check_aftersales
  → 全部通过，返回最后一轮的响应数据
Agent 验收关注程序有没有走对业务流程，例如找回正确订单、进入售后分支并执行资格检查
case = {
    "messages": [
        "帮我查一下 ORDER1005 的物流",
        "那还能退款吗？",
    ],
    "expected_intent": "aftersales_check",
    "expected_order_no": "ORDER1005",
    "expected_memory_used": True,
    "expected_tool": "check_aftersales",
}
"""
def verify_agent_case(client: httpx.Client, case: dict) -> dict:
    messages = case["messages"]
    if not messages:
        raise ValueError("An Agent evaluation case needs at least one message")

    session_id = "agent-eval-" + uuid4().hex

    for message in messages:
        response = client.post(
            "/api/v1/chat/agent/messages",
            json={"session_id": session_id, "content": message},
        )
        response.raise_for_status()
        result = response.json()["data"]

    for field in ("intent", "order_no", "memory_used"):
        expected_key = f"expected_{field}"
        if expected_key in case:
            assert result.get(field) == case[expected_key], (
                field, messages, case[expected_key], result.get(field)
            )

    if "expected_tool" in case:
        tools = [action["tool"] for action in result.get("actions") or []]
        assert case["expected_tool"] in tools, (
            messages, case["expected_tool"], tools
        )

    return result


#批量验收 Agent 的脚本
"""
读取 agent_eval_dataset.json
  → 逐条运行用例
      → 按顺序发送用例里的客户消息
      → 检查最后一轮的订单号、意图、记忆和工具调用
      → 记录这条用例的状态
  → 统计每种状态有多少条
  → 写入 agent_eval_report.json
"""
def run_agent_suite(client: httpx.Client, cases: list[dict]) -> dict:
    counts = {
        "passed": 0,
        "mismatch": 0,
        "request_error": 0,
        "skipped": 0,
    }
    rows = []

    for number, case in enumerate(cases, start=1):
        messages = case["messages"]
        row = {"case_number": number, "messages": messages}

        if case.get("expected_memory_used") is True and len(messages) < 2:
            row.update(
                status="skipped",
                reason="A fresh session has no prior turn for this memory case",
            )
        else:
            try:
                result = verify_agent_case(client, case)
            except AssertionError as exc:
                row.update(status="mismatch", error=str(exc))
            except httpx.HTTPError as exc:
                row.update(status="request_error", error=str(exc))
            else:
                row.update(
                    status="passed",
                    intent=result.get("intent"),
                    order_no=result.get("order_no"),
                    memory_used=result.get("memory_used"),
                )

        counts[row["status"]] += 1
        rows.append(row)
        print(f"[{number}/{len(cases)}] {row['status']}", flush=True)

    return {"total": len(rows), "counts": counts, "cases": rows}


def main() -> None:
    folder = Path("app/data/eval")
    parser = argparse.ArgumentParser(description="Run the Agent HTTP regression")
    parser.add_argument(
        "--output",
        type=Path,
        default=folder / "agent_eval_report.json",
        help="Path to the JSON report",
    )
    args = parser.parse_args()

    cases = json.loads(
        (folder / "agent_eval_dataset.json").read_text(encoding="utf-8")
    )

    with httpx.Client(base_url="http://127.0.0.1:8000", timeout=90) as client:
        report = run_agent_suite(client, cases)

    args.output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print("Counts:", report["counts"])
    print("Report:", args.output)


if __name__ == "__main__":
    main()