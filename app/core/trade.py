from hashlib import sha256
from secrets import compare_digest
from typing import Self

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.services.inventory_admission_service import InventoryAdmissionScope


# 一个进程服务一场单 SKU 活动。
# 活动配置由部署方提供，购买请求不能修改仓库和租户。
class TradeSettings(BaseSettings):

    # 读取所有以 SALE_ 开头的交易服务环境变量。
    model_config = SettingsConfigDict(
        env_prefix="sale_",
        extra="ignore",
    )

    # 活动编号每场唯一，和消费者订阅范围保持一致。
    tenant: str = Field(min_length=1, max_length=64)
    campaign: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    warehouse: str = Field(min_length=1, max_length=64)
    sku: str = Field(min_length=1, max_length=64)

    # 活动开放和结束时间，使用 Unix 秒。
    starts: int = Field(gt=0)
    ends: int = Field(gt=0)

    # 默认关闭购买入口，由部署配置显式开启。
    enabled: bool = False

    # 本地教学账号只向容器提供随机令牌的摘要。
    # 一个账号对应一个摘要。
    users: dict[str, str]

    # 启动服务前验证活动时间和账号配置。
    @model_validator(mode="after")
    def check_config(self) -> Self:

        # 活动开始时间必须早于结束时间。
        if self.starts >= self.ends or not self.users:
            raise ValueError("Invalid sale window or identities")

        # 防止两个账号使用同一个认证令牌。
        if len(set(self.users.values())) != len(self.users):
            raise ValueError("Duplicate token digest")

        # 检查账号编号和 SHA-256 摘要格式。
        for buyer, digest in self.users.items():
            if (
                not buyer.strip()
                or len(buyer) > 64
                or len(digest) != 64
                or any(
                    ch not in "0123456789abcdef"
                    for ch in digest
                )
            ):
                raise ValueError("Invalid buyer configuration")

        return self

    # 根据服务端配置生成活动范围。
    # 客户端不能自由指定仓库、租户或活动额度。
    def scope(self) -> InventoryAdmissionScope:
        return InventoryAdmissionScope(
            self.tenant,
            self.campaign,
            self.warehouse,
            self.sku,
        )

    # 根据客户端携带的登录令牌识别本地测试用户。
    # 服务端只比较令牌摘要，不保存或记录令牌原文。
    def authenticate(self, token: str) -> str | None:

        digest = sha256(token.encode()).hexdigest()

        for buyer, expected in self.users.items():

            if compare_digest(digest, expected):
                return buyer

        return None