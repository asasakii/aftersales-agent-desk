import asyncio
import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import httpx
from dotenv import dotenv_values


# 根据脚本文件所在位置找到项目根目录。
ROOT = Path(__file__).resolve().parents[2]

###################
# 简单的客户端模拟器。
# 模拟两个客户访问本地交易服务。
async def main() -> None:

    # 读取当前活动配置以及仅保存在本机的测试登录令牌。
    settings = dotenv_values(
        ROOT / ".env.flash-sale"
    )

    tokens = json.loads(
        (ROOT / ".env.flash-sale.tokens").read_text()
    )

    campaign = settings["SALE_CAMPAIGN"]

    path = f"/api/v1/flash-sales/{campaign}/purchases"

    body = {
        "sku": settings["SALE_SKU"]
    }

    # 复用本地 HTTP 客户端连接。
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:18084",
        trust_env=False,
    ) as http:

        # 根据用户和购买尝试名称发送一次 HTTP 请求。
        # 同名尝试使用同一个幂等键，方便模拟重复购买和冒用请求。
        async def send(
            user: str,
            attempt: str,
        ) -> httpx.Response:

            headers = {
                "Authorization": "Bearer " + tokens[user],

                "Idempotency-Key": str(
                    uuid5(
                        NAMESPACE_URL,
                        f"{campaign}/{attempt}",
                    )
                ),
            }

            return await http.post(
                path,
                json=body,
                headers=headers,
            )

        # Alice 同一次购买并发提交八次。
        replies = await asyncio.gather(
            *(
                send("alice", "first")
                for _ in range(8)
            )
        )

        # 输出第一次购买结果和相同回执的数量。
        print(
            "alice",
            [
                (r.status_code, r.json())
                for r in replies[:1]
            ],
        )

        print(
            "identical replies",
            sum(
                r.json() == replies[0].json()
                for r in replies
            ),
        )

        # Bob 冒用 Alice 的请求键。
        # Alice 换一个键尝试再次购买。
        # Bob 使用自己的购买键请求活动名额。
        for user, attempt in (
            ("bob", "first"),
            ("alice", "again"),
            ("bob", "second"),
        ):

            result = await send(
                user,
                attempt,
            )

            print(
                user,
                attempt,
                result.status_code,
                result.json(),
            )


if __name__ == "__main__":
    asyncio.run(main())