"""M2 review follow-up: per-instrument download dates and NSE symbol changes.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-10

- hist_downloads: covered range and download days of each instrument's Kite history, so a
  history is re-pulled after a later split or bonus (ADR-0016, amended).
- symbol_changes: NSE's published symbol-change list; renames resolve to one company before
  F&O membership periods are built (ADR-0017, amended).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "hist_downloads",
        sa.Column("instrument_token", sa.BigInteger(), nullable=False),
        sa.Column("covered_from", sa.Date(), nullable=False),
        sa.Column("covered_to", sa.Date(), nullable=False),
        sa.Column("oldest_pull_on", sa.Date(), nullable=False),
        sa.Column("last_pull_on", sa.Date(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "covered_to >= covered_from", name=op.f("ck_hist_downloads_valid_range")
        ),
        sa.CheckConstraint(
            "last_pull_on >= oldest_pull_on", name=op.f("ck_hist_downloads_pull_order")
        ),
        sa.ForeignKeyConstraint(
            ["instrument_token"],
            ["instruments.instrument_token"],
            name=op.f("fk_hist_downloads_instrument_token_instruments"),
        ),
        sa.PrimaryKeyConstraint("instrument_token", name=op.f("pk_hist_downloads")),
    )
    op.create_table(
        "symbol_changes",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("old_symbol", sa.Text(), nullable=False),
        sa.Column("new_symbol", sa.Text(), nullable=False),
        sa.Column("effective_date", sa.Date(), nullable=False),
        sa.Column("company_name", sa.Text(), nullable=True),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "old_symbol <> new_symbol", name=op.f("ck_symbol_changes_changes_symbol")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_symbol_changes")),
        sa.UniqueConstraint(
            "old_symbol",
            "effective_date",
            name=op.f("uq_symbol_changes_old_symbol_effective_date"),
        ),
    )
    for table in ("hist_downloads", "symbol_changes"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO algot_engine")
        op.execute(f"GRANT SELECT ON {table} TO algot_api, algot_backup")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE symbol_changes_id_seq TO algot_engine")


def downgrade() -> None:
    op.drop_table("symbol_changes")
    op.drop_table("hist_downloads")
