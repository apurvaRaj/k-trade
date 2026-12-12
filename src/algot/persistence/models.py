"""SQLAlchemy models: the PostgreSQL schema (architecture section 4 plus addendum section 4).

Rules carried by the schema itself:
- Money and prices are NUMERIC, never floats. Timestamps are timestamptz (UTC).
- Idempotency uniques: orders.client_order_id, orders.broker_order_id,
  orders (position_id, leg, exit_seq), executions.broker_trade_id, and
  signals (run_id, strategy_version, instrument_token, bar_ts).
- Limit orders only: order_type is LIMIT or SL (stop with limit price); MARKET is not a value.
- order_events and events are append-only; config_versions are immutable (database triggers,
  see migrations/versions/0001_initial_schema.py).
- candles_1m is range-partitioned by month on ts.
Enumerated values are CHECK constraints on text, so adding a value is a one-line migration.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    Numeric,
    PrimaryKeyConstraint,
    Table,
    Text,
    Time,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID, ExcludeConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

TIMESTAMPTZ = DateTime(timezone=True)
PRICE = Numeric(14, 4)
MONEY = Numeric(14, 2)

RUN_MODES = ("backtest", "paper", "live", "broker_test")
SIDES = ("LONG", "SHORT")
POSITION_STATES = (
    "ENTERING",
    "UNPROTECTED",
    "PROTECTED",
    "STOP_UNKNOWN",
    "DUAL_EXIT_RISK",
    "EXITING",
    "REVERSED",
    "FLATTENING",
    "CLOSED",
    "FLAT",
)
ORDER_LEGS = ("ENTRY", "STOP", "FLATTEN", "EMERGENCY_EXIT", "EXCESS_FLATTEN", "TEST")
SUBMISSION_STATES = ("PENDING_SUBMIT", "ACKED", "REJECTED_ON_SUBMIT", "UNKNOWN", "NOT_ACCEPTED")
BROKER_STATUSES = ("OPEN", "TRIGGER_PENDING", "COMPLETE", "CANCELLED", "REJECTED")
PENDING_ACTIONS = ("NONE", "MODIFY", "CANCEL")
PENDING_OUTCOMES = ("PENDING", "DONE", "REJECTED", "UNKNOWN")


def _in(column: str, values: tuple[str, ...]) -> str:
    quoted = ", ".join(f"'{v}'" for v in values)
    return f"{column} IN ({quoted})"


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=func.gen_random_uuid(),
    )


def _created_at() -> Mapped[datetime]:
    return mapped_column(server_default=func.now())


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    type_annotation_map = {  # noqa: RUF012
        datetime: TIMESTAMPTZ,
        date: Date,
        time: Time,
        str: Text,
        int: Integer,
        bool: Boolean,
        dict[str, Any]: JSONB,
        Decimal: PRICE,
    }


# ================================================================ reference data


class Instrument(Base):
    __tablename__ = "instruments"

    instrument_token: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    exchange: Mapped[str]
    tradingsymbol: Mapped[str]
    name: Mapped[str | None]
    isin: Mapped[str | None]
    instrument_type: Mapped[str]
    segment: Mapped[str]
    tick_size: Mapped[Decimal] = mapped_column(Numeric(10, 4))
    lot_size: Mapped[int]
    mis_allowed: Mapped[bool | None]
    valid_from: Mapped[date]
    valid_to: Mapped[date | None]
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())

    __table_args__ = (
        CheckConstraint("tick_size > 0", name="tick_size_positive"),
        CheckConstraint("valid_to IS NULL OR valid_to >= valid_from", name="valid_range"),
        Index(None, "exchange", "tradingsymbol"),
    )


class TradingCalendar(Base):
    __tablename__ = "trading_calendar"

    trade_date: Mapped[date] = mapped_column(primary_key=True)
    session_type: Mapped[str]
    open_time: Mapped[time | None]
    close_time: Mapped[time | None]
    note: Mapped[str | None]

    __table_args__ = (
        CheckConstraint(
            _in("session_type", ("NORMAL", "HOLIDAY", "SPECIAL", "MUHURAT")), name="session_type"
        ),
        CheckConstraint(
            "(session_type = 'HOLIDAY') = (open_time IS NULL AND close_time IS NULL)",
            name="hours_match_type",
        ),
    )


class Candle1m(Base):
    """One-minute bars. Raw prices; adjustment for corporate actions happens on read."""

    __tablename__ = "candles_1m"

    instrument_token: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("instruments.instrument_token")
    )
    source: Mapped[str]
    ts: Mapped[datetime]
    open: Mapped[Decimal]
    high: Mapped[Decimal]
    low: Mapped[Decimal]
    close: Mapped[Decimal]
    volume: Mapped[int] = mapped_column(BigInteger)
    unattributed_volume: Mapped[int] = mapped_column(BigInteger, server_default="0")
    quality_flags: Mapped[int] = mapped_column(server_default="0")
    incomplete_reason: Mapped[str | None]
    # When this row was last written, and the events row of the ingestion that wrote it
    # (provenance). For kite_hist rows, ingested_at is also the date as of which Kite had
    # adjusted the prices for corporate actions (ADR-0016).
    ingested_at: Mapped[datetime] = _created_at()
    ingest_event_id: Mapped[int | None] = mapped_column(BigInteger)

    __table_args__ = (
        PrimaryKeyConstraint("instrument_token", "source", "ts"),
        CheckConstraint(_in("source", ("live", "kite_hist")), name="source"),
        CheckConstraint("volume >= 0", name="volume_non_negative"),
        CheckConstraint("unattributed_volume >= 0", name="unattributed_non_negative"),
        CheckConstraint(
            "high >= low AND high >= open AND high >= close AND low <= open AND low <= close",
            name="ohlc_consistent",
        ),
        {"postgresql_partition_by": "RANGE (ts)"},
    )


class CorporateAction(Base):
    __tablename__ = "corporate_actions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    instrument_token: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("instruments.instrument_token")
    )
    ex_date: Mapped[date]
    action_type: Mapped[str]
    ratio_from: Mapped[Decimal] = mapped_column(Numeric(12, 4))
    ratio_to: Mapped[Decimal] = mapped_column(Numeric(12, 4))
    source: Mapped[str]
    created_at: Mapped[datetime] = _created_at()

    __table_args__ = (
        UniqueConstraint("instrument_token", "ex_date", "action_type"),
        CheckConstraint(_in("action_type", ("SPLIT", "BONUS")), name="action_type"),
        CheckConstraint("ratio_from > 0 AND ratio_to > 0", name="ratio_positive"),
    )


def _membership_exclusion(table: str, *equal_columns: str) -> ExcludeConstraint:
    """No two membership periods for the same key may overlap (needs btree_gist)."""
    elements: list[tuple[Any, str]] = [(col, "=") for col in equal_columns]
    elements.append((text("daterange(from_date, to_date, '[]')"), "&&"))
    return ExcludeConstraint(*elements, using="gist", name=f"ex_{table}_no_overlap")


class HistDownload(Base):
    """When each instrument's Kite history was downloaded (ADR-0016).

    Kite adjusts history for splits and bonuses as of the download day. ``oldest_pull_on`` is
    the earliest download day among the bars still stored for the covered range; once a split
    or bonus goes ex after it, the range is re-pulled so the whole series shares one basis.
    """

    __tablename__ = "hist_downloads"

    instrument_token: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("instruments.instrument_token"), primary_key=True
    )
    covered_from: Mapped[date]
    covered_to: Mapped[date]
    oldest_pull_on: Mapped[date]
    last_pull_on: Mapped[date]
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())

    __table_args__ = (
        CheckConstraint("covered_to >= covered_from", name="valid_range"),
        CheckConstraint("last_pull_on >= oldest_pull_on", name="pull_order"),
    )


class SymbolChange(Base):
    """NSE symbol changes (NSE's published symbol-change list), so renames stay one company.

    Used to resolve every symbol seen in NSE files to the company's latest symbol before
    F&O membership periods are built (ADR-0017).
    """

    __tablename__ = "symbol_changes"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    old_symbol: Mapped[str]
    new_symbol: Mapped[str]
    effective_date: Mapped[date]
    company_name: Mapped[str | None]
    source: Mapped[str]
    created_at: Mapped[datetime] = _created_at()

    __table_args__ = (
        UniqueConstraint("old_symbol", "effective_date"),
        CheckConstraint("old_symbol <> new_symbol", name="changes_symbol"),
    )


class FoMembership(Base):
    """Point-in-time F&O eligibility (to_date NULL = still eligible).

    Keyed by the company's latest NSE symbol (renames resolved through symbol_changes),
    because members that have since been delisted have no Kite instrument; instrument_token
    is NULL for them, which is what the survivorship part of the completeness report counts
    (ADR-0017).
    """

    __tablename__ = "fo_membership"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    tradingsymbol: Mapped[str]
    instrument_token: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("instruments.instrument_token")
    )
    from_date: Mapped[date]
    to_date: Mapped[date | None]
    source: Mapped[str]

    __table_args__ = (
        CheckConstraint("to_date IS NULL OR to_date >= from_date", name="valid_range"),
        _membership_exclusion("fo_membership", "instrument_token"),
        ExcludeConstraint(
            ("tradingsymbol", "="),
            (text("daterange(from_date, to_date, '[]')"), "&&"),
            using="gist",
            name="ex_fo_membership_symbol_no_overlap",
        ),
    )


class MarketHalt(Base):
    """Exchange halt or circuit-lock interval (instrument_token NULL = market-wide halt).

    Loaded from NSE notices or band files; the completeness report puts minutes inside these
    intervals in their own category (addendum P1-03).
    """

    __tablename__ = "market_halts"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    instrument_token: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("instruments.instrument_token")
    )
    kind: Mapped[str]
    start_ts: Mapped[datetime]
    end_ts: Mapped[datetime]
    source: Mapped[str]
    note: Mapped[str | None]
    created_at: Mapped[datetime] = _created_at()

    __table_args__ = (
        CheckConstraint(_in("kind", ("HALT", "CIRCUIT_LOCK")), name="kind"),
        CheckConstraint("end_ts > start_ts", name="valid_range"),
        Index(None, "instrument_token", "start_ts"),
    )


class IndexMembership(Base):
    """Point-in-time index membership, e.g. Nifty 500 (addendum section 4)."""

    __tablename__ = "index_membership"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    instrument_token: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("instruments.instrument_token")
    )
    index_name: Mapped[str]
    from_date: Mapped[date]
    to_date: Mapped[date | None]
    source: Mapped[str]

    __table_args__ = (
        CheckConstraint("to_date IS NULL OR to_date >= from_date", name="valid_range"),
        _membership_exclusion("index_membership", "instrument_token", "index_name"),
    )


# ================================================================ compliance evidence (M3)

COMPLIANCE_DATASETS = ("FO_BAN", "SURVEILLANCE", "PRICE_BAND")
COMPLIANCE_PARTS = ("ALL", "ASM", "GSM")
SURVEILLANCE_FRAMEWORKS = ("ASM_LT", "ASM_ST", "ASM_IBC", "GSM", "ESM", "OTHER")
BAND_KINDS = ("FIXED", "DYNAMIC")


class ComplianceFile(Base):
    """Provenance of every ingested compliance file: source, fetch time, checksum.

    Immutable (a trigger refuses UPDATE and DELETE, except a deliberate prune). The same
    content is ingested once per dataset (unique checksum), so re-running a load is a no-op.
    """

    __tablename__ = "compliance_files"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    dataset: Mapped[str]
    source: Mapped[str]
    uri: Mapped[str]
    file_date: Mapped[date | None]
    fetched_at: Mapped[datetime]
    fetched_at_basis: Mapped[str]
    sha256: Mapped[str]
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    rows: Mapped[int]
    loader_version: Mapped[str]
    notes: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    ingested_at: Mapped[datetime] = _created_at()

    __table_args__ = (
        UniqueConstraint("dataset", "sha256"),
        CheckConstraint(_in("dataset", COMPLIANCE_DATASETS), name="dataset"),
        CheckConstraint(
            _in("fetched_at_basis", ("download", "declared", "file_mtime")), name="basis"
        ),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_hex"),
        CheckConstraint("size_bytes > 0", name="size_positive"),
        CheckConstraint("rows >= 0", name="rows_non_negative"),
    )


class ComplianceCoverage(Base):
    """A complete list of ``dataset`` (one ``part`` of it) was ingested for ``trade_date``.

    The fail-closed rule rests on this table: a symbol's absence from a list means "not
    listed" only for dates covered here; any other date has no evidence. Surveillance needs
    both parts (ASM and GSM); ban lists and price bands have one part (ALL).
    """

    __tablename__ = "compliance_coverage"

    dataset: Mapped[str]
    part: Mapped[str]
    trade_date: Mapped[date]
    file_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("compliance_files.id"))

    __table_args__ = (
        PrimaryKeyConstraint("dataset", "part", "trade_date"),
        CheckConstraint(_in("dataset", COMPLIANCE_DATASETS), name="dataset"),
        CheckConstraint(_in("part", COMPLIANCE_PARTS), name="part"),
        CheckConstraint(
            "(dataset = 'SURVEILLANCE') = (part IN ('ASM', 'GSM'))", name="part_matches_dataset"
        ),
    )


class FoBanEntry(Base):
    """A security in the NSE F&O ban list (market-wide position limit) on a trade date."""

    __tablename__ = "fo_ban_entries"

    trade_date: Mapped[date]
    symbol: Mapped[str]  # the company's latest symbol (renames resolved, ADR-0017)
    raw_symbol: Mapped[str]  # as printed in the file
    file_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("compliance_files.id"))

    __table_args__ = (PrimaryKeyConstraint("trade_date", "symbol"),)


class SurveillanceEntry(Base):
    """A security under an ASM or GSM framework (or stage) on a trade date."""

    __tablename__ = "surveillance_entries"

    trade_date: Mapped[date]
    symbol: Mapped[str]
    framework: Mapped[str]
    stage: Mapped[str | None]
    raw_symbol: Mapped[str]
    file_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("compliance_files.id"))

    __table_args__ = (
        PrimaryKeyConstraint("trade_date", "symbol", "framework"),
        CheckConstraint(_in("framework", SURVEILLANCE_FRAMEWORKS), name="framework"),
    )


class PriceBand(Base):
    """The price band that applied to a security on a trade date (NSE complete band list).

    FIXED bands carry a percentage of the previous close; DYNAMIC means "No Band" in NSE's
    list (derivatives stocks: a dynamic operating range that flexes, not a fixed circuit).
    """

    __tablename__ = "price_bands"

    trade_date: Mapped[date]
    symbol: Mapped[str]
    series: Mapped[str]
    band_kind: Mapped[str]
    band_pct: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    raw_symbol: Mapped[str]
    file_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("compliance_files.id"))

    __table_args__ = (
        PrimaryKeyConstraint("trade_date", "symbol", "series"),
        CheckConstraint(_in("band_kind", BAND_KINDS), name="band_kind"),
        CheckConstraint("(band_kind = 'FIXED') = (band_pct IS NOT NULL)", name="pct_matches_kind"),
        CheckConstraint("band_pct IS NULL OR band_pct > 0", name="pct_positive"),
    )


# ================================================================ runs and config


class ConfigVersion(Base):
    """Immutable copy of the full non-secret config used by a run."""

    __tablename__ = "config_versions"

    id: Mapped[uuid.UUID] = _uuid_pk()
    config_hash: Mapped[str] = mapped_column(unique=True)
    config_text: Mapped[str]
    created_at: Mapped[datetime] = _created_at()


class Run(Base):
    __tablename__ = "runs"

    id: Mapped[uuid.UUID] = _uuid_pk()
    mode: Mapped[str]
    git_sha: Mapped[str]
    config_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("config_versions.id"))
    data_hash: Mapped[str | None]
    strategy_family: Mapped[str | None]
    holdout_used: Mapped[bool] = mapped_column(server_default="false")
    pinned: Mapped[bool] = mapped_column(server_default="false")
    status: Mapped[str] = mapped_column(server_default="RUNNING")
    started_at: Mapped[datetime] = _created_at()
    ended_at: Mapped[datetime | None]
    notes: Mapped[str | None]

    __table_args__ = (
        CheckConstraint(_in("mode", RUN_MODES), name="mode"),
        CheckConstraint(
            _in("status", ("RUNNING", "COMPLETED", "FAILED", "ABORTED")), name="status"
        ),
        CheckConstraint(
            "NOT holdout_used OR (mode = 'backtest' AND strategy_family IS NOT NULL)",
            name="holdout_needs_family",
        ),
        # Addendum v2.1.1 P0-09: the holdout is spent once per strategy family.
        Index(
            "uq_runs_holdout_per_family",
            "strategy_family",
            unique=True,
            postgresql_where=text("holdout_used"),
        ),
    )


class UniverseSnapshot(Base):
    __tablename__ = "universe_snapshots"

    id: Mapped[uuid.UUID] = _uuid_pk()
    trade_date: Mapped[date]
    config_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("config_versions.id"))
    created_at: Mapped[datetime] = _created_at()

    __table_args__ = (UniqueConstraint("trade_date", "config_version_id"),)


class UniverseMember(Base):
    __tablename__ = "universe_members"

    snapshot_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("universe_snapshots.id", ondelete="CASCADE"), primary_key=True
    )
    instrument_token: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("instruments.instrument_token"), primary_key=True
    )
    filter_values: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


# ================================================================ decision path


class Signal(Base):
    __tablename__ = "signals"

    id: Mapped[uuid.UUID] = _uuid_pk()
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("runs.id"))
    strategy_version: Mapped[str]
    instrument_token: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("instruments.instrument_token")
    )
    bar_ts: Mapped[datetime]
    side: Mapped[str]
    entry: Mapped[Decimal]
    stop: Mapped[Decimal]
    target: Mapped[Decimal | None]
    features: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = _created_at()

    __table_args__ = (
        UniqueConstraint("run_id", "strategy_version", "instrument_token", "bar_ts"),
        CheckConstraint(_in("side", SIDES), name="side"),
    )


class RiskDecision(Base):
    __tablename__ = "risk_decisions"

    id: Mapped[uuid.UUID] = _uuid_pk()
    signal_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("signals.id"), unique=True)
    decision: Mapped[str]
    qty: Mapped[int]
    reason: Mapped[str | None]
    checks: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    decided_at: Mapped[datetime] = _created_at()

    __table_args__ = (
        CheckConstraint(_in("decision", ("APPROVED", "REJECTED")), name="decision"),
        CheckConstraint(
            "(decision = 'APPROVED' AND qty > 0) OR (decision = 'REJECTED' AND qty = 0)",
            name="qty_matches_decision",
        ),
    )


class Position(Base):
    """Net quantity is signed (long > 0) and always equals the sum of its executions."""

    __tablename__ = "positions"

    id: Mapped[uuid.UUID] = _uuid_pk()
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("runs.id"))
    risk_decision_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("risk_decisions.id"), unique=True
    )
    instrument_token: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("instruments.instrument_token")
    )
    intended_side: Mapped[str]
    state: Mapped[str] = mapped_column(server_default="ENTERING")
    net_qty: Mapped[int] = mapped_column(server_default="0")
    max_entered_qty: Mapped[int] = mapped_column(server_default="0")
    avg_entry: Mapped[Decimal | None]
    realised_pnl: Mapped[Decimal] = mapped_column(MONEY, server_default="0")
    charges: Mapped[Decimal] = mapped_column(MONEY, server_default="0")
    net_pnl: Mapped[Decimal] = mapped_column(MONEY, server_default="0")
    opened_at: Mapped[datetime] = _created_at()
    closed_at: Mapped[datetime | None]
    version: Mapped[int] = mapped_column(server_default="1")

    __table_args__ = (
        CheckConstraint(_in("intended_side", SIDES), name="intended_side"),
        CheckConstraint(_in("state", POSITION_STATES), name="state"),
        CheckConstraint("max_entered_qty >= 0", name="max_entered_non_negative"),
    )
    __mapper_args__ = {"version_id_col": version}  # noqa: RUF012


class Order(Base):
    """Holds everything needed to rebuild the exact broker request (addendum P1-05)."""

    __tablename__ = "orders"

    id: Mapped[uuid.UUID] = _uuid_pk()
    client_order_id: Mapped[str] = mapped_column(unique=True)
    broker_order_id: Mapped[str | None] = mapped_column(unique=True)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("runs.id"))
    position_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("positions.id"))
    leg: Mapped[str]
    exit_seq: Mapped[int] = mapped_column(server_default="0")
    exchange: Mapped[str]
    instrument_token: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("instruments.instrument_token")
    )
    tradingsymbol: Mapped[str]
    transaction_type: Mapped[str]
    product: Mapped[str] = mapped_column(server_default="MIS")
    variety: Mapped[str] = mapped_column(server_default="regular")
    order_type: Mapped[str]
    validity: Mapped[str] = mapped_column(server_default="DAY")
    qty: Mapped[int]
    filled_qty: Mapped[int] = mapped_column(server_default="0")
    limit_price: Mapped[Decimal]
    trigger_price: Mapped[Decimal | None]
    tag: Mapped[str]
    strategy_version: Mapped[str | None]
    config_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("config_versions.id"))
    submission: Mapped[str] = mapped_column(server_default="PENDING_SUBMIT")
    broker_status: Mapped[str | None]
    pending_action: Mapped[str] = mapped_column(server_default="NONE")
    pending_outcome: Mapped[str | None]
    modify_count: Mapped[int] = mapped_column(server_default="0")
    created_at: Mapped[datetime] = _created_at()
    submitted_at: Mapped[datetime | None]
    updated_at: Mapped[datetime] = _created_at()
    version: Mapped[int] = mapped_column(server_default="1")

    __table_args__ = (
        UniqueConstraint("position_id", "leg", "exit_seq"),
        CheckConstraint(_in("leg", ORDER_LEGS), name="leg"),
        CheckConstraint("exit_seq >= 0", name="exit_seq_non_negative"),
        CheckConstraint(_in("transaction_type", ("BUY", "SELL")), name="transaction_type"),
        CheckConstraint("product = 'MIS'", name="product_mis_only"),
        CheckConstraint("variety = 'regular'", name="variety"),
        # No MARKET or SL-M: limit orders only (ADR-007).
        CheckConstraint(_in("order_type", ("LIMIT", "SL")), name="order_type_limit_only"),
        CheckConstraint("validity = 'DAY'", name="validity"),
        CheckConstraint("qty > 0", name="qty_positive"),
        CheckConstraint("filled_qty >= 0 AND filled_qty <= qty", name="filled_within_qty"),
        CheckConstraint("limit_price > 0", name="limit_price_positive"),
        CheckConstraint("(order_type = 'SL') = (trigger_price IS NOT NULL)", name="trigger_iff_sl"),
        CheckConstraint("tag ~ '^[ST][A-Z2-7]{1,19}$'", name="tag_format"),
        CheckConstraint("(leg = 'TEST') = (tag LIKE 'T%')", name="test_leg_tag"),
        CheckConstraint(_in("submission", SUBMISSION_STATES), name="submission"),
        CheckConstraint(
            "broker_status IS NULL OR " + _in("broker_status", BROKER_STATUSES),
            name="broker_status",
        ),
        CheckConstraint(_in("pending_action", PENDING_ACTIONS), name="pending_action"),
        CheckConstraint(
            "(pending_action = 'NONE') = (pending_outcome IS NULL) AND "
            "(pending_outcome IS NULL OR " + _in("pending_outcome", PENDING_OUTCOMES) + ")",
            name="pending_outcome",
        ),
        CheckConstraint(
            "position_id IS NOT NULL OR leg = 'TEST'", name="position_required_unless_test"
        ),
        # Kite's cap on modifications of one order (ADR-0021).
        CheckConstraint(
            "modify_count >= 0 AND modify_count <= 25", name="modify_count_within_broker_cap"
        ),
        Index(None, "run_id", "submission"),
        # One live exit-side order per position (ADR-0014, A-ONE-EXIT-ORDER).
        Index(
            "uq_orders_one_live_exit_per_position",
            "position_id",
            unique=True,
            postgresql_where=text(
                "leg IN ('STOP', 'FLATTEN', 'EMERGENCY_EXIT') "
                "AND submission IN ('PENDING_SUBMIT', 'ACKED', 'UNKNOWN') "
                "AND (broker_status IS NULL OR broker_status IN ('OPEN', 'TRIGGER_PENDING'))"
            ),
        ),
    )
    __mapper_args__ = {"version_id_col": version}  # noqa: RUF012


class OrderEvent(Base):
    """Append-only: every state change and every raw broker update, including duplicates."""

    __tablename__ = "order_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id"))
    event_type: Mapped[str]
    from_state: Mapped[dict[str, Any] | None]
    to_state: Mapped[dict[str, Any] | None]
    request_body: Mapped[dict[str, Any] | None]
    broker_payload: Mapped[dict[str, Any] | None]
    exchange_ts: Mapped[datetime | None]
    received_at: Mapped[datetime]
    created_at: Mapped[datetime] = _created_at()

    __table_args__ = (Index(None, "order_id", "id"),)


class Execution(Base):
    """A broker trade. signed_qty is positive for buys, negative for sells."""

    __tablename__ = "executions"

    id: Mapped[uuid.UUID] = _uuid_pk()
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id"))
    broker_trade_id: Mapped[str] = mapped_column(unique=True)
    signed_qty: Mapped[int]
    price: Mapped[Decimal]
    exchange_ts: Mapped[datetime]
    received_at: Mapped[datetime]
    charges_est: Mapped[Decimal] = mapped_column(MONEY)
    charge_model_version: Mapped[str]
    charges_broker: Mapped[Decimal | None] = mapped_column(MONEY)
    created_at: Mapped[datetime] = _created_at()

    __table_args__ = (
        CheckConstraint("signed_qty <> 0", name="signed_qty_non_zero"),
        CheckConstraint("price > 0", name="price_positive"),
        Index(None, "order_id"),
    )


# ================================================================ audit and operations


class Event(Base):
    """Append-only domain event log (breaker trips, incidents, holdout runs, ...)."""

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("runs.id"))
    correlation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    type: Mapped[str]
    payload: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    occurred_at: Mapped[datetime]
    created_at: Mapped[datetime] = _created_at()

    __table_args__ = (Index(None, "run_id", "type"), Index(None, "correlation_id"))


class AlertOutbox(Base):
    __tablename__ = "alerts_outbox"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    event_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("events.id"))
    severity: Mapped[str]
    channel: Mapped[str] = mapped_column(server_default="telegram")
    body: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="PENDING")
    attempts: Mapped[int] = mapped_column(server_default="0")
    next_attempt_at: Mapped[datetime] = _created_at()
    last_error: Mapped[str | None]
    sent_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = _created_at()

    __table_args__ = (
        CheckConstraint(_in("severity", ("INFO", "WARNING", "CRITICAL")), name="severity"),
        CheckConstraint(_in("status", ("PENDING", "SENT", "FAILED")), name="status"),
        Index(
            "ix_alerts_outbox_pending",
            "next_attempt_at",
            postgresql_where=text("status = 'PENDING'"),
        ),
    )


class Command(Base):
    """Operator requests to the engine. The api role may only insert here."""

    __tablename__ = "commands"

    id: Mapped[uuid.UUID] = _uuid_pk()
    command: Mapped[str]
    params: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    source: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="PENDING")
    result: Mapped[dict[str, Any] | None]
    created_at: Mapped[datetime] = _created_at()
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("source", ("api", "telegram", "cli")), name="source"),
        CheckConstraint(
            _in("status", ("PENDING", "RUNNING", "DONE", "REJECTED", "FAILED")), name="status"
        ),
        Index("ix_commands_pending", "created_at", postgresql_where=text("status = 'PENDING'")),
    )


class Reconciliation(Base):
    __tablename__ = "reconciliations"

    id: Mapped[uuid.UUID] = _uuid_pk()
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("runs.id"))
    trigger: Mapped[str]
    outcome: Mapped[str]
    details: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime]

    __table_args__ = (
        CheckConstraint(_in("outcome", ("CLEAN", "RESOLVED", "MISMATCH")), name="outcome"),
    )


class DailyLedger(Base):
    """Three P&L levels kept apart (addendum v2.1.1): estimated, broker, contract note."""

    __tablename__ = "daily_ledger"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    trade_date: Mapped[date] = mapped_column(ForeignKey("trading_calendar.trade_date"))
    run_mode: Mapped[str]
    trades: Mapped[int] = mapped_column(server_default="0")
    realised_pnl_est: Mapped[Decimal] = mapped_column(MONEY, server_default="0")
    charges_est: Mapped[Decimal] = mapped_column(MONEY, server_default="0")
    net_pnl_est: Mapped[Decimal] = mapped_column(MONEY, server_default="0")
    pnl_broker: Mapped[Decimal | None] = mapped_column(MONEY)
    pnl_contract_note: Mapped[Decimal | None] = mapped_column(MONEY)
    peak_exposure: Mapped[Decimal] = mapped_column(MONEY, server_default="0")
    peak_daily_loss: Mapped[Decimal] = mapped_column(MONEY, server_default="0")
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _created_at()

    __table_args__ = (
        UniqueConstraint("trade_date", "run_mode"),
        CheckConstraint(_in("run_mode", ("paper", "live")), name="run_mode"),
    )


class RunningCost(Base):
    """Costs that count toward the Rs 25,000 venture stop (data plan, VPS, ...)."""

    __tablename__ = "running_costs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    incurred_on: Mapped[date]
    category: Mapped[str]
    amount_inr: Mapped[Decimal] = mapped_column(MONEY)
    note: Mapped[str | None]
    created_at: Mapped[datetime] = _created_at()

    __table_args__ = (CheckConstraint("amount_inr > 0", name="amount_positive"),)


class BrokerSession(Base):
    """Daily broker access token, encrypted at rest (encryption implemented in M4)."""

    __tablename__ = "broker_sessions"

    id: Mapped[uuid.UUID] = _uuid_pk()
    broker: Mapped[str] = mapped_column(server_default="kite")
    broker_user_id: Mapped[str]
    access_token_enc: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]


APPEND_ONLY_TABLES = ("order_events", "events")
IMMUTABLE_TABLES = ("config_versions",)


def table_of(model: type[Base]) -> Table:
    """The Core table of a model, typed for insert/update/select in jobs."""
    table = model.__table__
    if not isinstance(table, Table):  # pragma: no cover - every model maps a table
        raise TypeError(f"{model.__name__} is not mapped to a table")
    return table
