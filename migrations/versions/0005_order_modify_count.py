"""M4: count broker modifications per order.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-12

- orders.modify_count: modifications the broker accepted (or may have accepted) for this
  order. Kite refuses a 26th modification, so the column is capped at 25 in the database;
  the OMS replaces the order before that (ADR-0022).
- uq_orders_one_live_exit_per_position: at most one live exit-side order (stop, flatten,
  emergency exit) per position, enforced by a partial unique index (ADR-0014,
  A-ONE-EXIT-ORDER). An order is live from its intent until the broker reports it terminal
  or the submission is refused; UNKNOWN is live.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LIVE_EXIT = (
    "leg IN ('STOP', 'FLATTEN', 'EMERGENCY_EXIT') "
    "AND submission IN ('PENDING_SUBMIT', 'ACKED', 'UNKNOWN') "
    "AND (broker_status IS NULL OR broker_status IN ('OPEN', 'TRIGGER_PENDING'))"
)


def upgrade() -> None:
    op.add_column(
        "orders",
        sa.Column("modify_count", sa.Integer(), server_default="0", nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_orders_modify_count_within_broker_cap"),
        "orders",
        "modify_count >= 0 AND modify_count <= 25",
    )
    op.create_index(
        "uq_orders_one_live_exit_per_position",
        "orders",
        ["position_id"],
        unique=True,
        postgresql_where=sa.text(LIVE_EXIT),
    )


def downgrade() -> None:
    op.drop_index("uq_orders_one_live_exit_per_position", table_name="orders")
    op.drop_constraint(op.f("ck_orders_modify_count_within_broker_cap"), "orders", type_="check")
    op.drop_column("orders", "modify_count")
