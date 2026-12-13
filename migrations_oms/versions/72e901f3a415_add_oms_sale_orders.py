"""Link flash-sale reservations to OMS orders."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import DATETIME

revision = "72e901f3a415"
down_revision = "98595f7b3d60"
branch_labels = None
depends_on = None


# 仅新增秒杀扩展表，不修改已有订单头和商品行。
def upgrade() -> None:
    op.create_table(
        "oms_sale_orders",
        sa.Column("request_id", sa.Uuid(), primary_key=True),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("oms_orders.id", ondelete="RESTRICT"),
                  nullable=False, unique=True),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("campaign_id", sa.String(64), nullable=False),
        sa.Column("warehouse_id", sa.String(64), nullable=False),
        sa.Column("admission_stream_id", sa.String(41), nullable=False),
        sa.Column("expires_at", DATETIME(fsp=6), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("status IN ('pending_payment','cancelled','stock_confirmed')",
                           name="ck_oms_sale_status"),
    )
    # 后台仅扫描仍需核对的待支付单。
    op.create_index("ix_oms_sale_open", "oms_sale_orders", ["status", "request_id"])


# 回滚前禁止丢弃已创建订单的关联信息。
def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT 1 FROM oms_sale_orders LIMIT 1")):
        raise RuntimeError("Archive and reconcile sale orders before downgrade")
    op.drop_table("oms_sale_orders")
