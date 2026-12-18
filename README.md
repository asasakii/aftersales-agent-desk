# AfterSales Agent Desk

**AgentMall-跨境电商智能交易客服平台 · 个人独立开发与扩展项目**

项目围绕跨境电商的两类业务展开。客服侧通过对话查询订单、解释政策、核实补发库存并提交人工审核。交易侧处理限量商品抢购，从请求入队、库存预占到创建待支付订单，并在预占到期后释放库存、回补活动名额。

## 客服如何处理一条补发请求

客户先问「请查 ORDER900001 的物流」，随后追问「那这单能补发1件 SKU: ACCESSORY-BLACK 吗？」

1. **恢复订单上下文**　受控模式下，聊天入口先核验令牌和会话归属。LangGraph 从检查点或近期客户消息找回订单号，服务端再次校验订单归属。
2. **选择只读工具**　外层图保留通用政策问答和会话管理。复杂请求进入受约束的 ReAct 子图，DeepSeek 根据每次工具结果决定下一步。进程内 MCP 提供订单查询、售后规则、补发库存、工单进度和知识库检索。补发资格通过后才开放库存工具，后端再通过 OMS 和库存服务核实明细与可用量。
3. **限制执行范围**　每轮最多调用五个工具，每个工具最多一次。模型一次只能选择一个工具，不能修改客户、订单、仓库和补发数量。服务端根据真实工具结果组织回复。
4. **审批后建工单**　客户明确提交时携带 UUID 格式的 `review_key`。符合条件且库存充足时生成 15 分钟有效的待审申请。同一客户重试应复用原键。审核员批准时再次检查资格，在同一个 MySQL 事务里记录决定、创建工单并写日志。此操作不预占库存、不发货。

### 受控模式的本地运行

已有 MySQL、OMS 和库存服务时，在仓库根目录执行以下命令。首次运行才需要生成配置。请勿提交或分享根目录的 `.env`。本机脚本从中读取演练令牌，Compose 只向对应容器传递账号摘要和必要配置。

```bash
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m alembic upgrade head
.venv/bin/python -m app.scripts.demo_support prepare
docker compose up -d --build --wait agent
.venv/bin/python -m app.scripts.demo_support ask
.venv/bin/python -m app.scripts.demo_support stream
```

演示脚本使用合成订单 ORDER900001 和仓库 WH-DE-01。用 `inspect ID` 查看审批，人工核实后选择 `approve ID` 或 `reject ID` 替换上面的 `ask`。同一份演示凭据会复用同一个申请键。

- 多轮对话使用 `/api/v1/chat/sessions`、`/api/v1/chat/messages` 和 `/api/v1/chat/agent/messages/stream`。单轮演示使用 `/api/v1/support/messages` 和相应的 `/stream`。工具分支的 SSE 发送事件和最终结果。
- 客户请求使用客户 Bearer 令牌。审核接口 `/api/v1/support/reviews/{id}` 与原订单、工单、知识库和管理 API 需要审核员令牌。后台页面可输入审核员令牌。
- 未配置账号时旧接口沿用本地演示模式，不可暴露到公网。静态测试账号只适合本地联调。

对于「退款一般多久到账」这类政策问题，系统从售后知识库检索依据。Markdown 文档按标题层级切分并保留来源，查询时融合 Milvus 向量检索与 Elasticsearch BM25 结果，去重后用于生成回答。

## 限量商品抢购

```text
购买请求 → 交易 API → Redis Lua 校验限购、扣减名额并写入 Stream
                                    ↓
                              sale-worker
                                    ↓
                   库存 API 预占 → OMS 幂等建单 → XACK

预占到期 → 释放库存 → Outbox 回补活动名额
                   ↘ OMS 核对状态并取消订单
```

购买接口返回 HTTP 202 表示请求已入队。消费者核对预占结果和有效期后，在同一个 OMS 事务中写入订单头、商品行与购买关联记录。重复投递沿用原购买编号，结合 MySQL 唯一约束和行锁避免重复建单。

## 技术栈

| 模块 | 主要技术 |
| --- | --- |
| 对话与工作流 | Python、FastAPI、LangChain、LangGraph、DeepSeek、SSE |
| 知识检索与评测 | Milvus、Elasticsearch、BM25、Rerank、Ragas |
| 订单与库存 | MySQL、SQLAlchemy、Alembic、Redis Lua、Redis Stream |
| 部署与联调 | Docker Compose、HTTPX、asyncio |

## 本地验证

| 场景 | 测试结果 |
| --- | --- |
| 政策检索 | 20 份政策文档、63 道题，按题集关键词判定。纯向量检索 Hit@1 为 58/63（92.06%），混合检索为 59/63（93.65%）。 |
| 客服路由 | 调整 4 条分流规则并恢复追问识别后，同一组 19 条可执行用例从 14 条通过提高到 19 条通过。另 1 条缺少会话前文，两轮均跳过。 |
| 秒杀购买 | 9,000 个合成账号在 5 秒内发起 10,000 次购买请求，含 1,000 次同键重试。购买入口实测约 2,000 RPS，HTTP P95 为 98.82 ms。 |
| 订单对账 | 单 SKU 限量 50 件，55 次入队回执对应 50 次独立购买，其余 9,945 次请求因额度耗尽被拒绝。50 笔预占、50 张待支付订单及商品明细逐笔一致。 |

以上吞吐量仅适用于本地单轮短时购买入口测试。当前交易流程覆盖待支付订单和超时取消，未接入真实支付。详见[秒杀压测报告与复现步骤](benchmarks/flash_sale/order_results/README.md)。

## 代码入口

- [客服应用](app/main.py) · [业务服务](app/services/) · [售后政策样例](app/data/knowledge/)
- [交易服务](app/trade_main.py) · [订单服务](app/oms_main.py) · [库存服务](app/inventory_main.py)
- [Stream 消费者](app/scripts/consume_inventory_stream.py) · [自动建单与状态核对](app/services/oms_sale_service.py)
- [基础服务编排](compose.yaml) · [交易服务编排](compose.trade.yaml)

## 项目来源

知识库政策文档内容来自 [CustomServiceAgent 固定版本](https://github.com/Kabuda/CustomServiceAgent/tree/ce3a76deb20dd7facdb110a178ab11feb42c378f)。个人开发工作包括客服后端、工单、RAG检索、知识库管理、客服分流优化、补发库存工具调用、OMS 与库存服务、秒杀交易链路，以及相应的容器化部署、压测和订单对账。
