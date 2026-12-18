"""在正式项目根目录运行。本地凭据只写入被忽略的 .env 文件。"""
import hashlib
import json
import os
import secrets
import sys
from pathlib import Path
from uuid import uuid4

import httpx

from dotenv import dotenv_values

config = Path(__file__).resolve().parents[2] / ".env"


# 首次使用创建测试令牌，Compose 仅读取摘要。重复运行复用同一个申请键。
def prepare():
    if {"SUPPORT_ACCOUNTS", "SUPPORT_DEMO_TOKENS"} & dotenv_values(config).keys():
        raise SystemExit("已有测试配置，请复用。")
    os.umask(0o077)
    accounts = []
    tokens = {"key": str(uuid4())}
    for role, name in [("customer", "USER-FULFILLMENT-TEST"), ("reviewer", "staff-01")]:
        token = secrets.token_urlsafe(32)
        tokens[role] = token
        accounts.append([role, name, hashlib.sha256(token.encode()).hexdigest()])
    # 只追加新配置，保留已有注释和变量顺序。
    with config.open("a", encoding="utf-8") as f:
        config.chmod(0o600)
        f.write("\n# 客服演练，明文令牌仅限本机\n")
        f.write("SUPPORT_DEMO_TOKENS='" + json.dumps(tokens) + "'\n")
        f.write("SUPPORT_ACCOUNTS='" + json.dumps(accounts) + "'\n")


# 默认使用项目的合成订单。审核操作必须由操作者显式选择。
def run(action):
    tokens = json.loads(dotenv_values(config)["SUPPORT_DEMO_TOKENS"])
    role = "customer" if action in {"ask", "stream"} else "reviewer"
    with httpx.Client(base_url="http://127.0.0.1:18080/api/v1/support/",
                      headers={"Authorization": "Bearer " + tokens[role]},
                      trust_env=False, timeout=35) as http:
        if role == "customer":
            body = {"order_no":"ORDER900001","review_key":tokens["key"],
                    "question":"请查物流、核实补发资格和库存。我申请补发1件 SKU: ACCESSORY-BLACK。"}
            resp = http.post("messages" if action=="ask" else "messages/stream", json=body)
        elif action == "inspect":
            resp = http.get("reviews/" + sys.argv[2])
        elif action in {"approve","reject"}:
            resp = http.post("reviews/" + sys.argv[2], json={"approve":action=="approve"})
        else:
            raise SystemExit("prepare / ask / stream / inspect ID / approve ID / reject ID")
        print(resp.status_code, resp.text)
        resp.raise_for_status()


if __name__ == "__main__":
    if sys.argv[1] == "prepare":
        prepare()
    else:
        run(sys.argv[1])
