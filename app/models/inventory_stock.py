from sqlalchemy import CheckConstraint, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.models.base import TimestampMixin


# 为库存服务单独登记数据库表，供库存的 Alembic 迁移使用。
class InventoryBase(DeclarativeBase):
    pass


# 一行表示一个仓库中一个 SKU 的库存余额。最小库存管理单元
class InventoryStockBalance(InventoryBase, TimestampMixin):
    __tablename__ = "inventory_stock_balances"
    __table_args__ = ( #三条数据库级 CHECK 约束
        # 在库数与已预占数各自必须是非负数。
        CheckConstraint( #在库量非负
            "on_hand_quantity >= 0",
            name="ck_inventory_stock_on_hand_nonnegative",
        ),
        CheckConstraint( #预占量非负
            "reserved_quantity >= 0",
            name="ck_inventory_stock_reserved_nonnegative",
        ),
        # 预占来自现有库存，所以预占总量不能超过在库量。
        CheckConstraint(
            "reserved_quantity <= on_hand_quantity",
            name="ck_inventory_stock_reserved_lte_on_hand",
        ),
    )

    # 联合主键：同一仓库和同一 SKU 的组合只允许有一条余额记录。
    warehouse_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    sku: Mapped[str] = mapped_column(String(64), primary_key=True)

    # 保存原始数量，供查询与后续的预占、确认和释放操作使用。
    on_hand_quantity: Mapped[int] = mapped_column(nullable=False)
    reserved_quantity: Mapped[int] = mapped_column(nullable=False)

    # 读取当前余额时计算可用量，确保它和两个原始数量始终一致。
    @property
    def available_quantity(self) -> int:
        return self.on_hand_quantity - self.reserved_quantity