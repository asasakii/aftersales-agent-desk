# AfterSales Agent Desk

**AgentMall-跨境电商智能交易客服平台 · 个人独立开发与扩展项目**

项目围绕跨境电商的两类业务展开。客服侧通过对话查询订单、解释政策、核实补发库存并提交人工审核。交易侧处理限量商品抢购，从请求入队、库存预占到创建待支付订单，并在预占到期后释放库存、回补活动名额。

## 客服如何处理一条补发请求

假设客户刚查过一笔订单，接着问「收到的配件坏了，能再寄一个吗？」

1. **理解追问**　Agent 从会话历史中找到关联订单，结合当前消息识别售后意图。LangGraph 根据判断结果进入对应的业务节点。
2. **核实履约条件**　需要核实补发库存时，DeepSeek 通过工具调用查询 OMS 商品明细，再按 SKU 和仓库查询可用库存。
3. **提交人工审核**　需要人工决定的补发请求会创建或复用工单。库存查询是只读操作，模型不会直接扣减库存或执行发货。
4. **追踪处理过程**　客服端通过 SSE 接收流式回复。开发者可以用 `trace_id` 关联聊天记录、节点日志与检索来源。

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
