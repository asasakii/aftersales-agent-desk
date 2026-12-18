"""客服库增加独立审批记录。"""
from alembic import op
import sqlalchemy as sa

revision = "1497be392af1"
down_revision = "9091902f4b7d"
branch_labels = depends_on = None


# 显式固定本版本的数据库结构，避免后续 ORM 变化影响历史迁移。
def upgrade():
    op.create_table(
        "support_reviews",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(64), nullable=False),
        sa.Column("order_no", sa.String(64), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("reviewer", sa.String(64)),
        sa.Column("ticket_no", sa.String(64), unique=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )


# 拒绝直接丢弃现有审批记录。
def downgrade():
    if op.get_bind().scalar(sa.text("SELECT 1 FROM support_reviews LIMIT 1")):
        raise RuntimeError("Archive reviews before downgrade")
    op.drop_table("support_reviews")
