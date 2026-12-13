"""index expired inventory reservations

Revision ID: 57b585b958b1
Revises: 52a812a2dd62
Create Date: 2026-12-12 14:07:12.670546

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '57b585b958b1'
down_revision: Union[str, Sequence[str], None] = '52a812a2dd62'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# 建立查找到期预占所用的索引。
def upgrade() -> None:
    op.create_index(
        "ix_inventory_reservations_expiry",
        "inventory_reservations",
        ["status", "settlement_status", "expires_at"],
    )


# 回退时移除此索引。
def downgrade() -> None:
    op.drop_index(
        "ix_inventory_reservations_expiry",
        table_name="inventory_reservations",
    )