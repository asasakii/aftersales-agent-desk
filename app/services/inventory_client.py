import httpx

from app.schemas.inventory import (
    InventoryStock,
    ReserveInventoryRequest,
    ReserveInventoryResponse,
)


# 封装库存系统的只读查询接口，按 SKU 和仓库返回校验过的库存数据。
class InventoryClient:
    # 接收调用方配置好的异步 HTTP 客户端。
    def __init__(self, client: httpx.AsyncClient) -> None:
        # 复用调用方管理的连接池和超时设置。
        self._client = client

    # 查询指定仓库的 SKU 可用量。库存系统明确返回 404 时，返回 None。
    async def get_stock(self, *, sku: str, warehouse_id: str) -> InventoryStock | None:
        # 由 HTTPX 编码查询参数并向库存系统发送 GET 请求。
        response = await self._client.get(
            "stock",
            params={"sku": sku, "warehouse_id": warehouse_id},
        )

        # 区分查不到库存记录和上游故障，后者交给调用方处理。
        if response.status_code == 404:
            return None
        response.raise_for_status()

        # 解析响应正文，并校验标识和可用量。
        stock = InventoryStock.model_validate_json(response.content)

        # 核对返回记录所属的 SKU 和仓库，避免使用其他仓库或商品的数量。
        if stock.sku != sku or stock.warehouse_id != warehouse_id:
            raise ValueError("Inventory response does not match the requested SKU and warehouse")

        # 返回已确认归属的库存记录，业务层可据此比较可用量和申请数量。
        return stock
        
        
    # 提交预占请求，核对库存服务实际记录的业务结果。
    async def reserve(self, request: ReserveInventoryRequest) -> ReserveInventoryResponse:
        response = await self._client.post(
            "reservations", json=request.model_dump(mode="json")
        )

        # 库存不足和库存不存在也是已落库的终态，解析其响应正文。
        expected_status = {
            200: "reserved",
            409: "insufficient_stock",
            404: "stock_not_found",
        }.get(response.status_code)
        if expected_status is None:
            response.raise_for_status()
            raise ValueError("Unexpected inventory reservation HTTP status")

        # 只有响应形状、状态和请求标识都匹配时，才视为已得到终态。
        result = ReserveInventoryResponse.model_validate_json(response.content)
        if (
            result.status != expected_status
            or result.model_dump(exclude={"status"}) != request.model_dump()
        ):
            raise ValueError("Inventory reservation response does not match the request")

        return result