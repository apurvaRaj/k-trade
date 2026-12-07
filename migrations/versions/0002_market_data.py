"""M2 market data: candle provenance, symbol-keyed F&O membership, market halts.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-07

- candles_1m.ingest_event_id: the events row of the ingestion that last wrote the bar.
- fo_membership keyed by NSE symbol; instrument_token becomes nullable for members that were
  delisted and have no Kite instrument (ADR-0017). The table holds no rows before M2.
- market_halts: halt and circuit-lock intervals for the completeness report (addendum P1-03).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("candles_1m", sa.Column("ingest_event_id", sa.BigInteger(), nullable=True))

    op.add_column("fo_membership", sa.Column("tradingsymbol", sa.Text(), nullable=False))
    op.alter_column(
        "fo_membership", "instrument_token", existing_type=sa.BigInteger(), nullable=True
    )
    op.execute(
        "ALTER TABLE fo_membership ADD CONSTRAINT ex_fo_membership_symbol_no_overlap"
        " EXCLUDE USING gist (tradingsymbol WITH =, daterange(from_date, to_date, '[]') WITH &&)"
    )

    op.create_table(
        "market_halts",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("instrument_token", sa.BigInteger(), nullable=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("start_ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("kind IN ('HALT', 'CIRCUIT_LOCK')", name=op.f("ck_market_halts_kind")),
        sa.CheckConstraint("end_ts > start_ts", name=op.f("ck_market_halts_valid_range")),
        sa.ForeignKeyConstraint(
            ["instrument_token"],
            ["instruments.instrument_token"],
            name=op.f("fk_market_halts_instrument_token_instruments"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_market_halts")),
    )
    op.create_index(
        op.f("ix_market_halts_instrument_token_start_ts"),
        "market_halts",
        ["instrument_token", "start_ts"],
        unique=False,
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON market_halts TO algot_engine")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE market_halts_id_seq TO algot_engine")
    op.execute("GRANT SELECT ON market_halts TO algot_api, algot_backup")


def downgrade() -> None:
    op.drop_index(op.f("ix_market_halts_instrument_token_start_ts"), table_name="market_halts")
    op.drop_table("market_halts")
    op.drop_constraint("ex_fo_membership_symbol_no_overlap", "fo_membership")
    op.execute("DELETE FROM fo_membership WHERE instrument_token IS NULL")
    op.alter_column(
        "fo_membership", "instrument_token", existing_type=sa.BigInteger(), nullable=False
    )
    op.drop_column("fo_membership", "tradingsymbol")
    op.drop_column("candles_1m", "ingest_event_id")
