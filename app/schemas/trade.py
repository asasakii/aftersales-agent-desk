from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


# 单件商品购买请求。
# 用户只需要指定想购买的商品规格。
class Purchase(BaseModel):

    # 拒绝客户端额外提供的用户、仓库、租户和购买数量等字段。
    model_config = ConfigDict(extra="forbid")

    sku: str = Field(
        min_length=1,
        max_length=64,
    )


# 交易服务成功受理购买请求后返回的排队回执。
# 该回执只说明请求已经成功进入队列。
class Receipt(BaseModel):

    # 服务端生成的稳定业务请求编号。
    request_id: UUID

    # 后续由抢购结果查询接口提供最终处理进度。
    status: Literal["queued"] = "queued"