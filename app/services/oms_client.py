from urllib.parse import quote #把订单号编码成可以放进 URL 的字符串

import httpx

from app.schemas.oms import OmsOrderItems


# 封装 OMS 的订单明细接口，向售后流程提供校验过的商品行。
class OmsClient:
    # 接收调用方配置好的异步 HTTP 客户端。
    def __init__(self, client: httpx.AsyncClient) -> None:
        # 保存客户端供后续请求复用，连接池和超时由调用方管理。
        self._client = client

    # 根据订单号读取商品明细。OMS 明确返回 404 时，返回 None。
    async def get_order_items(self, order_no: str) -> OmsOrderItems | None:
        # 将订单号编码成 URL 路径片段，再向 OMS 发起异步 GET 请求。
        order_path = quote(order_no, safe="")
        response = await self._client.get(f"orders/{order_path}/items")

        # 按当前接口契约处理订单不存在。其他 HTTP 错误交给调用方处理。
        if response.status_code == 404:
            return None
        response.raise_for_status()

        # 把响应正文解析为订单明细，并用上一轮的模型校验每条商品行。
        result = OmsOrderItems.model_validate_json(response.content)

        # 核对请求和响应属于同一订单，避免用错商品行去查库存。
        if result.order_no != order_no:
            raise ValueError("OMS returned a different order number")

        # 将校验后的明细交给售后流程，后续可按订单行读取 SKU 和购买数量。
        return result