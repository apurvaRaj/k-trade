"""Historical compliance evidence: F&O ban lists, ASM/GSM lists, price bands.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-11

- compliance_files: provenance of every ingested file (source, fetch time, SHA-256), immutable.
- compliance_coverage: the dates (and parts) for which a complete list was ingested; the
  backtest treats every other date as "no evidence" and excludes the instrument-day
  (fail closed, ADR-0019).
- fo_ban_entries, surveillance_entries, price_bands: the lists themselves, by trade date.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DATASETS = "dataset IN ('FO_BAN', 'SURVEILLANCE', 'PRICE_BAND')"
TABLES = (
    "compliance_files",
    "compliance_coverage",
    "fo_ban_entries",
    "surveillance_entries",
    "price_bands",
)


def _file_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["file_id"], ["compliance_files.id"], name=op.f(f"fk_{table}_file_id_compliance_files")
    )


def upgrade() -> None:
    op.create_table(
        "compliance_files",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("dataset", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("uri", sa.Text(), nullable=False),
        sa.Column("file_date", sa.Date(), nullable=True),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fetched_at_basis", sa.Text(), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("rows", sa.Integer(), nullable=False),
        sa.Column("loader_version", sa.Text(), nullable=False),
        sa.Column(
            "notes",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "ingested_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(DATASETS, name=op.f("ck_compliance_files_dataset")),
        sa.CheckConstraint(
            "fetched_at_basis IN ('download', 'declared', 'file_mtime')",
            name=op.f("ck_compliance_files_basis"),
        ),
        sa.CheckConstraint(
            "sha256 ~ '^[0-9a-f]{64}$'", name=op.f("ck_compliance_files_sha256_hex")
        ),
        sa.CheckConstraint("size_bytes > 0", name=op.f("ck_compliance_files_size_positive")),
        sa.CheckConstraint("rows >= 0", name=op.f("ck_compliance_files_rows_non_negative")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_compliance_files")),
        sa.UniqueConstraint("dataset", "sha256", name=op.f("uq_compliance_files_dataset_sha256")),
    )
    op.create_table(
        "compliance_coverage",
        sa.Column("dataset", sa.Text(), nullable=False),
        sa.Column("part", sa.Text(), nullable=False),
        sa.Column("trade_date", sa.Date(), nullable=False),
        sa.Column("file_id", sa.BigInteger(), nullable=False),
        sa.CheckConstraint(DATASETS, name=op.f("ck_compliance_coverage_dataset")),
        sa.CheckConstraint(
            "part IN ('ALL', 'ASM', 'GSM')", name=op.f("ck_compliance_coverage_part")
        ),
        sa.CheckConstraint(
            "(dataset = 'SURVEILLANCE') = (part IN ('ASM', 'GSM'))",
            name=op.f("ck_compliance_coverage_part_matches_dataset"),
        ),
        _file_fk("compliance_coverage"),
        sa.PrimaryKeyConstraint(
            "dataset", "part", "trade_date", name=op.f("pk_compliance_coverage")
        ),
    )
    op.create_table(
        "fo_ban_entries",
        sa.Column("trade_date", sa.Date(), nullable=False),
        sa.Column("symbol", sa.Text(), nullable=False),
        sa.Column("raw_symbol", sa.Text(), nullable=False),
        sa.Column("file_id", sa.BigInteger(), nullable=False),
        _file_fk("fo_ban_entries"),
        sa.PrimaryKeyConstraint("trade_date", "symbol", name=op.f("pk_fo_ban_entries")),
    )
    op.create_table(
        "surveillance_entries",
        sa.Column("trade_date", sa.Date(), nullable=False),
        sa.Column("symbol", sa.Text(), nullable=False),
        sa.Column("framework", sa.Text(), nullable=False),
        sa.Column("stage", sa.Text(), nullable=True),
        sa.Column("raw_symbol", sa.Text(), nullable=False),
        sa.Column("file_id", sa.BigInteger(), nullable=False),
        sa.CheckConstraint(
            "framework IN ('ASM_LT', 'ASM_ST', 'ASM_IBC', 'GSM', 'ESM', 'OTHER')",
            name=op.f("ck_surveillance_entries_framework"),
        ),
        _file_fk("surveillance_entries"),
        sa.PrimaryKeyConstraint(
            "trade_date", "symbol", "framework", name=op.f("pk_surveillance_entries")
        ),
    )
    op.create_table(
        "price_bands",
        sa.Column("trade_date", sa.Date(), nullable=False),
        sa.Column("symbol", sa.Text(), nullable=False),
        sa.Column("series", sa.Text(), nullable=False),
        sa.Column("band_kind", sa.Text(), nullable=False),
        sa.Column("band_pct", sa.Numeric(6, 2), nullable=True),
        sa.Column("raw_symbol", sa.Text(), nullable=False),
        sa.Column("file_id", sa.BigInteger(), nullable=False),
        sa.CheckConstraint(
            "band_kind IN ('FIXED', 'DYNAMIC')", name=op.f("ck_price_bands_band_kind")
        ),
        sa.CheckConstraint(
            "(band_kind = 'FIXED') = (band_pct IS NOT NULL)",
            name=op.f("ck_price_bands_pct_matches_kind"),
        ),
        sa.CheckConstraint(
            "band_pct IS NULL OR band_pct > 0", name=op.f("ck_price_bands_pct_positive")
        ),
        _file_fk("price_bands"),
        sa.PrimaryKeyConstraint("trade_date", "symbol", "series", name=op.f("pk_price_bands")),
    )
    # Provenance rows never change; a deliberate prune (algot.allow_prune) may delete them.
    op.execute(
        """
        CREATE TRIGGER compliance_files_immutable
        BEFORE UPDATE OR DELETE ON compliance_files
        FOR EACH ROW EXECUTE FUNCTION algot_refuse_change()
        """
    )
    for table in TABLES:
        op.execute(f"GRANT SELECT, INSERT, DELETE ON {table} TO algot_engine")
        op.execute(f"GRANT SELECT ON {table} TO algot_api, algot_backup")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE compliance_files_id_seq TO algot_engine")


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS compliance_files_immutable ON compliance_files")
    for table in reversed(TABLES):
        op.drop_table(table)
