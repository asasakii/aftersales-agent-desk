from uuid import UUID

from sqlalchemy import CheckConstraint, String, Uuid, Index
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.models.base import TimestampMixin
from datetime import datetime
from sqlalchemy.dialects.mysql import DATETIME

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
        
        
# 保存每次预占请求及其处理结果，供客户端重试时查询。
class InventoryReservation(InventoryBase, TimestampMixin):
    __tablename__ = "inventory_reservations"
    __table_args__ = (
        CheckConstraint(
            "quantity > 0",
            name="ck_inventory_reservations_quantity_positive",
        ),
        CheckConstraint(
            "status IN ('pending', 'reserved', 'insufficient_stock', 'stock_not_found')",
            name="ck_inventory_reservations_status",
        ),
        # 只有成功预占过库存的记录，才可以有结算结果。
        CheckConstraint(
            "settlement_status IS NULL OR "
            "(status = 'reserved' AND settlement_status IN ('confirmed', 'released'))",
            name="ck_inventory_reservations_settlement",
        ),
        # 先定位已成功预占、尚未结算的记录，再按到期时间查找。
        Index(
            "ix_inventory_reservations_expiry",
            "status",
            "settlement_status",
            "expires_at",
        ),#给后台定时任务"扫描超时未结算的预占记录"用的复合索引
        #SELECT *
        #FROM inventory_reservations  
        #WHERE status = 'reserved'                    -- 已成功预占
        #AND settlement_status IS NULL              -- 尚未结算
        #AND expires_at < NOW()                     -- 已到期
        #ORDER BY expires_at;                         -- 可选
    )

    # 一个 UUID 只能对应一条记录。数据库主键提供并发下的唯一性。
    request_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    
    # 保存最初入队的 Redis Stream 消息编号。
    # 普通库存预占和历史预占记录没有这项信息，因此允许为空。
    # 后续回补名额时，需要核对 Redis 中保存的原始扣额记录，
    # 避免迟到的旧事件错误地修改重新初始化的活动额度。
    admission_stream_id: Mapped[str | None] = mapped_column(
        String(41),
        nullable=True,
    )
    # 保存本次预占所属的租户。
    # 相同活动编号可能被不同租户使用，回补名额时需要区分租户。
    # 历史预占记录和普通库存预占允许没有活动来源
    tenant_id: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )
    # 保存本次库存预占对应的活动编号。
    # 超时释放时，结合租户、仓库和 SKU 定位原来的 Redis 活动额度。
    # 例如 DEC-FLASH 表示十二月限时抢购活动。
    campaign_id: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )
    # 同时保存原请求参数。重试时可以核对是否在复用同一笔请求。
    # 查无库存记录时也要记住查询结果，所以这里记录请求中的标识。
    warehouse_id: Mapped[str] = mapped_column(String(64), nullable=False)
    sku: Mapped[str] = mapped_column(String(64), nullable=False)
    quantity: Mapped[int] = mapped_column(nullable=False)

    # pending 只在事务内部用于区分首次处理。
    # 正常提交时，记录已经变为 reserved、insufficient_stock 或 stock_not_found。
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    # 空值表示尚未结算。保留 status 作为首次预占的结果。
    settlement_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # 以 UTC 存储到期时间。历史预占和失败请求可以没有到期时间。
    expires_at: Mapped[datetime | None] = mapped_column(DATETIME(fsp=6), nullable=True)
    """
    status="reserved" 表示这笔请求当初预占成功。
    超时货已放回，由 settlement_status="released" 和最新库存余额体现
    """
    
    
# 记录需要恢复 Redis 活动名额的库存释放事件。
# 后续由库存释放事务写入，由独立后台进程读取并执行回补。
# 即使 Redis 暂时不可用，待处理任务也能保留在 MySQL 中。
class InventoryQuotaRestoreOutbox(InventoryBase, TimestampMixin):

    # 库存数据库中的活动名额回补事件表。
    __tablename__ = "inventory_quota_restore_outbox"

    # 在数据库层限制事件的合法数据范围，
    # 同时为后台进程查询到期任务建立复合索引。
    __table_args__ = (

        # 每条回补事件必须对应正数数量。
        # 防止错误数据导致 Redis 名额减少或产生无意义的回补任务。
        CheckConstraint(
            "quantity > 0",
            name="ck_inventory_quota_restore_quantity",
        ),

        # 限制事件状态，避免写入后台进程无法识别的状态值。
        CheckConstraint(
            "status IN ('pending', 'processed', 'skipped', 'failed')",
            name="ck_inventory_quota_restore_status",
        ),

        # 已尝试处理的次数不能为负数。
        CheckConstraint(
            "attempt_count >= 0",
            name="ck_inventory_quota_restore_attempt_count",
        ),

        # 后台进程优先查询仍在等待处理、且已经到达重试时间的事件。
        # 先按状态过滤，再按下次执行时间查找，最后使用请求 ID 稳定排序。
        Index(
            "ix_inventory_quota_restore_due",
            "status",
            "next_attempt_at",
            "request_id",
        ),
    )

    # 沿用原库存预占请求的 UUID 作为回补事件主键。
    # 当前一笔库存预占最多对应一条活动名额回补事件。
    # 数据库主键防止同一次释放产生多条重复事件。
    request_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
    )

    # 保存原预占所属的租户。
    # 回补时需要结合租户标识定位原来的 Redis 活动额度。
    tenant_id: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )

    # 保存原预占所属的活动编号。
    # 普通库存预占没有活动来源，不应该创建此类回补事件。
    campaign_id: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )

    # 保存原预占所属仓库，避免回补到其他仓库的活动额度。
    warehouse_id: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )

    # 保存原预占对应的商品规格。
    # 租户、活动、仓库和 SKU 共同确定 Redis 中的活动范围。
    sku: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )

    # 保存本次需要恢复的活动名额数量。
    # 当前秒杀业务每次购买一件，使用原预占数量作为回补依据。
    quantity: Mapped[int] = mapped_column(
        nullable=False,
    )

    # 记录事件当前处理状态。
    # pending 表示待处理或等待重试。
    # processed 表示已经成功完成回补。
    # skipped 表示已经确认该事件无需继续回补。
    # failed 表示需要进一步人工核对或处理。
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        server_default="pending",
    )

    # 记录事件已经尝试处理的次数。
    # 创建时尚未执行 Redis 回补，所以初始值为 0。
    attempt_count: Mapped[int] = mapped_column(
        nullable=False,
        server_default="0",
    )

    # 保存下一次允许后台进程尝试执行回补的 UTC 时间。
    # 首次创建事件时由库存释放事务显式写入数据库当前时间。
    # 暂时失败后，可以将该时间向后推迟，避免持续频繁访问异常服务。
    next_attempt_at: Mapped[datetime] = mapped_column(
        DATETIME(fsp=6),
        nullable=False,
    )

    # 保存事件结束处理的 UTC 时间。
    # 新创建或等待重试的事件尚未结束，因此允许为空。
    processed_at: Mapped[datetime | None] = mapped_column(
        DATETIME(fsp=6),
        nullable=True,
    )

    # 保存最近一次处理失败的简短原因，供后续排查。
    # 只记录经过筛选的错误摘要，避免保存密码、连接地址和敏感业务数据。
    last_error: Mapped[str | None] = mapped_column(
        String(512),
        nullable=True,
    )