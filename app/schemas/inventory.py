from pydantic import BaseModel, Field


# 定义库存系统返回的库存记录，表示指定 SKU 在指定仓库的当前可用量。
class InventoryStock(BaseModel):
    # 保留商品和仓库标识，供客户端核对查询结果是否对应原请求。
    sku: str = Field(min_length=1) #Stock Keeping Unit，库存单位 库存系统用来识别某个具体商品规格的编码
    warehouse_id: str = Field(min_length=1)

    # 按本地模拟接口约定，可用量是非负整数，0 表示已知无可用库存。
    available_quantity: int = Field(ge=0, strict=True)