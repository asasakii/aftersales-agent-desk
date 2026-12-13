"""add reservation expiry

Revision ID: 52a812a2dd62
Revises: 769a8cc73ba7
Create Date: 2026-12-12 13:46:14.052699

"""
from typing import Sequence, Union

from alembic import op, context
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

# revision identifiers, used by Alembic.
revision: str = '52a812a2dd62'
down_revision: Union[str, Sequence[str], None] = '769a8cc73ba7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# 为新预占准备到期时间。已有记录保留 NULL。
def upgrade() -> None:
    op.add_column(
        "inventory_reservations",
        sa.Column("expires_at", mysql.DATETIME(fsp=6), nullable=True),
    )


# 有尚未结算的期限记录时，保留正在生效的截止时间。
def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Reservation expiry downgrade requires a live data check")

    active_deadline = op.get_bind().scalar(sa.text(
        "SELECT 1 FROM inventory_reservations "
        "WHERE expires_at IS NOT NULL AND settlement_status IS NULL LIMIT 1"
    ))
    if active_deadline is not None:
        raise RuntimeError("Cannot downgrade while reservation deadlines are active")

    op.drop_column("inventory_reservations", "expires_at")