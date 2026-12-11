"""Create Agent run logs."""

from alembic import op
import sqlalchemy as sa


revision = "c91b02e0f734"
down_revision = "534e5cec9391"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_run_logs",
        sa.Column("id", sa.Integer(), autoincrement=True, primary_key=True),
        sa.Column("trace_id", sa.String(64)),
        sa.Column("session_id", sa.String(64)),
        sa.Column("user_message", sa.Text(), nullable=False),
        sa.Column("intent", sa.String(64)),
        sa.Column("order_no", sa.String(64)),
        sa.Column("ticket_no", sa.String(64)),
        sa.Column("answer", sa.Text()),
        sa.Column("state_json", sa.Text()),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("error_message", sa.Text()),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    )
    for column in ("trace_id", "session_id", "intent", "order_no", "ticket_no"):
        op.create_index(f"ix_agent_run_logs_{column}", "agent_run_logs", [column])


def downgrade() -> None:
    op.drop_table("agent_run_logs")
