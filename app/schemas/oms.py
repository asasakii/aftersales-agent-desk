from pydantic import BaseModel, Field


# 定义 OMS 返回的一条订单商品行，供售后流程确认商品和原购买数量。
class OmsOrderLine(BaseModel):
    # 标识订单里的具体一行。同一个 SKU 出现多次时，靠订单行 ID 区分。
    line_id: str = Field(min_length=1)

    # 保存商品的 SKU。后续库存客户端用它和仓库标识查询可用量。
    sku: str = Field(min_length=1)

    # 校验这一行的原购买数量。只接受大于 0 的整数，例如 1。
    # strict=True 会拒绝字符串 "1" 和布尔值 True。
    quantity: int = Field(gt=0, strict=True)


# 定义 OMS 返回的整份商品明细，把订单号和该订单下的商品行放在一起。
class OmsOrderItems(BaseModel):
    # 保存响应所属的订单号。下一步的 HTTP 客户端会用它核对是否查对了订单。
    order_no: str = Field(min_length=1)

    # 逐条按 OmsOrderLine 校验商品行，后续可通过 items[0].sku 读取 SKU。
    # 空列表表示这次响应没有提供可用的商品行，由售后流程决定如何提示客户。
    items: list[OmsOrderLine]