from datetime import datetime

from pydantic import BaseModel, Field, model_validator
from typing import Literal
from uuid import UUID

# 定义库存系统返回的库存记录，表示指定 SKU 在指定仓库的当前可用量。
class InventoryStock(BaseModel):
    # 保留商品和仓库标识，供客户端核对查询结果是否对应原请求。
    sku: str = Field(min_length=1) #Stock Keeping Unit，库存单位 库存系统用来识别某个具体商品规格的编码
    warehouse_id: str = Field(min_length=1)

    # 按本地模拟接口约定，可用量是非负整数，0 表示已知无可用库存。
    available_quantity: int = Field(ge=0, strict=True)
    

# 定义库存预占请求。
# 普通库存预占与秒杀库存预占共用该模型。
# 秒杀请求需要额外携带租户和活动编号，用于后续定位活动来源。
class ReserveInventoryRequest(BaseModel):

    # 标识一次独立的库存预占请求。
    # 客户端重试、Stream 消息重投时必须沿用原来的 request_id。
    request_id: UUID
    # Redis Stream 编号由毫秒数和消息序号组成。
    # 普通库存预占没有对应的 Stream 消息，因此允许省略。
    admission_stream_id: str | None = Field(
        default=None,
        max_length=41,
        pattern=r"^[0-9]{1,20}-[0-9]{1,20}$",
    )
    
    # 活动所属租户。
    # 普通库存预占允许不传，秒杀预占必须与 campaign_id 一起提供。
    tenant_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
    )

    # 活动编号。
    # 同一个仓库的同一个 SKU 可以参与不同的秒杀活动。
    campaign_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
    )

    # 指定库存所属仓库。
    # 仓库编号与 SKU 共同定位需要预占的库存余额。
    warehouse_id: str = Field(
        min_length=1,
        max_length=64,
    )

    # 指定具体的商品规格。
    sku: str = Field(
        min_length=1,
        max_length=64,
    )

    # 预占数量必须是正整数。
    # strict=True 避免将字符串或布尔值隐式转换为整数。
    quantity: int = Field(
        gt=0,
        le=2_147_483_647,
        strict=True,
    )

    # 在各字段完成类型和长度校验后，检查活动来源是否完整。
    # 两个来源字段必须同时提供，或者同时为空。
    @model_validator(mode="after")
    def validate_campaign_source(self) -> "ReserveInventoryRequest":

        # 分别判断租户和活动编号是否已经提供。
        has_tenant = self.tenant_id is not None
        has_campaign = self.campaign_id is not None
        # 当前 Redis 秒杀准入协议每次只允许放行一件商品。
        # 只有具备完整活动来源的单件预占才能关联 Stream 消息。
        if self.admission_stream_id is not None and (
            not has_tenant
            or not has_campaign
            or self.quantity != 1
        ):
            raise ValueError(
                "Stream admission requires a campaign and quantity 1"
            )
        # 两个布尔值不同，说明只提供了其中一个来源字段。
        # 这类请求无法在后续释放库存时准确定位原来的活动。
        if has_tenant != has_campaign:
            raise ValueError(
                "tenant_id and campaign_id must be provided together"
            )

        # 拒绝完全由空白字符组成的活动标识。
        # 保留合法标识原文，避免修改后与 Redis 中的活动 Key 不一致。
        if self.tenant_id is not None and not self.tenant_id.strip():
            raise ValueError("tenant_id must not be blank")

        if self.campaign_id is not None and not self.campaign_id.strip():
            raise ValueError("campaign_id must not be blank")

        # 返回通过校验的当前模型实例。
        return self


# 定义库存预占响应。
# 继承请求模型中的全部业务参数，并增加实际预占结果。
# 客户端可以核对响应是否对应原来的请求及活动来源。
class ReserveInventoryResponse(ReserveInventoryRequest):

    # 明确库存服务允许返回的三种业务结果。
    # pending 仅用于数据库事务内部，不作为最终响应返回。
    status: Literal[
        "reserved",
        "insufficient_stock",
        "stock_not_found",
    ]
    
  
# 将已经保存的结算结果限制为两个固定值。
ReservationSettlementStatus = Literal["confirmed", "released"]


# 接收确认扣减或释放动作。库存数量从已有预占单读取。
class SettleInventoryRequest(BaseModel):
    action: Literal["confirm", "release"]


# 返回该预占单已经提交的结算结果。
class SettleInventoryResponse(BaseModel):
    request_id: UUID
    settlement_status: ReservationSettlementStatus


# 预占结果只说明当时有没有货。
# 快照额外说明现在是否仍然允许建单。
class ReservationSnapshot(ReserveInventoryResponse):

    # None 表示尚未确认扣减或释放。
    settlement_status: ReservationSettlementStatus | None

    # 预占截止时间，使用库存数据库的 UTC 时间。
    expires_at: datetime | None