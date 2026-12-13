"""add reservation settlement status

Revision ID: 769a8cc73ba7
Revises: 84a862f18800
Create Date: 2026-12-12 13:20:34.723305

"""
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '769a8cc73ba7'
down_revision: Union[str, Sequence[str], None] = '84a862f18800'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# 新增结算结果，历史预占记录从 NULL 开始。
def upgrade() -> None:
    op.add_column(
        "inventory_reservations",
        sa.Column("settlement_status", sa.String(length=16), nullable=True),
    )
    # 有结算结果的前提是本次请求确实预占过库存。
    op.create_check_constraint(
        "ck_inventory_reservations_settlement",
        "inventory_reservations",
        "settlement_status IS NULL OR "
        "(status = 'reserved' AND settlement_status IN ('confirmed', 'released'))",
    )


# 只允许在无结算记录时回退，避免丢失已经生效的业务终态。
def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("Reservation settlement downgrade requires a live data check")
    settled = op.get_bind().scalar(sa.text(
        "SELECT 1 FROM inventory_reservations WHERE settlement_status IS NOT NULL LIMIT 1"
    ))
    if settled is not None:
        raise RuntimeError("Cannot downgrade while reservation settlements exist")

    op.drop_constraint(
        "ck_inventory_reservations_settlement", "inventory_reservations", type_="check"
    )
    op.drop_column("inventory_reservations", "settlement_status")