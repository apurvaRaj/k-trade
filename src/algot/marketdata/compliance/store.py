"""Store and read historical compliance evidence (F&O ban, ASM/GSM, price bands).

Write path: every file is recorded in ``compliance_files`` with its source, fetch time and
SHA-256 before any of its rows; the dates it is a complete list for are claimed in
``compliance_coverage``. Loading the same content again is a no-op. A different file for an
already covered date is refused unless ``replace`` is set (then the old rows for that date
go, and the old file stays in ``compliance_files`` as history).

Read path: ``load_evidence`` answers per symbol and date with True, False or None. None
(no evidence) is returned whenever the date is not covered, or, for price bands, when a
covered list has no row for the symbol. The backtest treats None as "not eligible"
(fail closed, ADR-0019).

Symbols are resolved to the company's latest NSE symbol before they are stored, the same
key F&O membership uses (ADR-0017); the symbol as printed is kept in ``raw_symbol``.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import Connection, Table, and_, delete, select
from sqlalchemy.dialects.postgresql import insert

from algot.marketdata.compliance.parsers import (
    BandRow,
    BanList,
    SurveillanceInterval,
    SurveillanceRow,
)
from algot.marketdata.symbol_changes import SymbolResolver
from algot.persistence.models import (
    ComplianceCoverage,
    ComplianceFile,
    FoBanEntry,
    PriceBand,
    SurveillanceEntry,
    table_of,
)

LOADER_VERSION = "compliance-1"
EQ_SERIES = "EQ"


class Dataset(StrEnum):
    FO_BAN = "FO_BAN"
    SURVEILLANCE = "SURVEILLANCE"
    PRICE_BAND = "PRICE_BAND"


PARTS: Mapping[Dataset, tuple[str, ...]] = {
    Dataset.FO_BAN: ("ALL",),
    Dataset.SURVEILLANCE: ("ASM", "GSM"),
    Dataset.PRICE_BAND: ("ALL",),
}
_ENTRIES: Mapping[Dataset, type[Any]] = {
    Dataset.FO_BAN: FoBanEntry,
    Dataset.SURVEILLANCE: SurveillanceEntry,
    Dataset.PRICE_BAND: PriceBand,
}


class CoverageConflict(Exception):
    """A date is already covered by a different file."""


class EffectiveDateError(Exception):
    pass


@dataclass(frozen=True)
class SourceFile:
    dataset: Dataset
    source: str  # e.g. nse_fo_secban, nse_sec_list, nse_api_asm, import_csv
    uri: str  # URL or file name it came from
    content: bytes
    fetched_at: datetime
    basis: str  # download, declared or file_mtime
    file_date: date | None = None
    notes: Mapping[str, Any] = field(default_factory=dict)

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.content).hexdigest()


@dataclass
class IngestResult:
    file_ids: list[int] = field(default_factory=list)
    new_files: int = 0
    dates: list[date] = field(default_factory=list)  # dates newly claimed
    already: list[date] = field(default_factory=list)  # dates this same file already covered
    rows: int = 0

    def merge(self, other: IngestResult) -> None:
        self.file_ids += other.file_ids
        self.new_files += other.new_files
        self.dates += other.dates
        self.already += other.already
        self.rows += other.rows


# ---------------------------------------------------------------- effective dates


def next_session(day: date, sessions: Sequence[date]) -> date:
    """The first session strictly after ``day`` (a band list dated D applies from D+1)."""
    later = [s for s in sessions if s > day]
    if not later:
        raise EffectiveDateError(f"no session after {day} in the calendar")
    return min(later)


def session_after(moment: datetime, opens: Mapping[date, datetime]) -> date:
    """The first session whose open is after ``moment`` (a snapshot applies from there)."""
    later = [d for d, at in opens.items() if at > moment]
    if not later:
        raise EffectiveDateError(f"no session opens after {moment.isoformat()}")
    return min(later)


# ---------------------------------------------------------------- write path


def _record_file(conn: Connection, src: SourceFile, rows: int) -> tuple[int, bool]:
    t = table_of(ComplianceFile)
    sha = src.sha256
    existing = conn.execute(
        select(t.c.id).where(t.c.dataset == src.dataset.value, t.c.sha256 == sha)
    ).scalar_one_or_none()
    if existing is not None:
        return int(existing), False
    fid = conn.execute(
        t.insert()
        .values(
            dataset=src.dataset.value,
            source=src.source,
            uri=src.uri,
            file_date=src.file_date,
            fetched_at=src.fetched_at,
            fetched_at_basis=src.basis,
            sha256=sha,
            size_bytes=len(src.content),
            rows=rows,
            loader_version=LOADER_VERSION,
            notes=dict(src.notes),
        )
        .returning(t.c.id)
    ).scalar_one()
    return int(fid), True


def _claim(
    conn: Connection, dataset: Dataset, part: str, day: date, file_id: int, replace: bool
) -> bool:
    """Claim ``day`` for ``file_id``. False if the same file already holds it."""
    cov = table_of(ComplianceCoverage)
    key = and_(cov.c.dataset == dataset.value, cov.c.part == part, cov.c.trade_date == day)
    current = conn.execute(select(cov.c.file_id).where(key)).scalar_one_or_none()
    if current == file_id:
        return False
    if current is not None:
        if not replace:
            raise CoverageConflict(
                f"{dataset.value} {part} {day} is already covered by compliance file "
                f"{current}; pass replace to supersede it"
            )
        entries = table_of(_ENTRIES[dataset])
        conn.execute(
            delete(entries).where(entries.c.trade_date == day, entries.c.file_id == current)
        )
        # Other parts of the same date backed by the old file lose their evidence too.
        conn.execute(
            delete(cov).where(
                cov.c.dataset == dataset.value,
                cov.c.trade_date == day,
                cov.c.file_id == current,
            )
        )
    conn.execute(
        insert(cov).values(dataset=dataset.value, part=part, trade_date=day, file_id=file_id)
    )
    return True


def _resolve(resolver: SymbolResolver | None, symbol: str, day: date) -> str:
    return resolver.current(symbol, day) if resolver is not None else symbol


def _insert(conn: Connection, table: Table, rows: list[dict[str, Any]], keys: Sequence[str]) -> int:
    unique: dict[tuple[Any, ...], dict[str, Any]] = {}
    for r in rows:
        unique.setdefault(tuple(r[k] for k in keys), r)
    if unique:
        conn.execute(insert(table), list(unique.values()))
    return len(unique)


def store_ban_list(
    conn: Connection,
    src: SourceFile,
    ban: BanList,
    resolver: SymbolResolver | None = None,
    *,
    replace: bool = False,
) -> IngestResult:
    fid, new = _record_file(conn, src, len(ban.symbols))
    res = IngestResult([fid], int(new))
    if not _claim(conn, Dataset.FO_BAN, "ALL", ban.trade_date, fid, replace):
        res.already.append(ban.trade_date)
        return res
    d = ban.trade_date
    rows = [
        {"trade_date": d, "symbol": _resolve(resolver, s, d), "raw_symbol": s, "file_id": fid}
        for s in ban.symbols
    ]
    res.rows = _insert(conn, table_of(FoBanEntry), rows, ("trade_date", "symbol"))
    res.dates.append(d)
    return res


def store_price_bands(
    conn: Connection,
    src: SourceFile,
    rows: Sequence[BandRow],
    trade_date: date,
    resolver: SymbolResolver | None = None,
    *,
    replace: bool = False,
) -> IngestResult:
    fid, new = _record_file(conn, src, len(rows))
    res = IngestResult([fid], int(new))
    if not _claim(conn, Dataset.PRICE_BAND, "ALL", trade_date, fid, replace):
        res.already.append(trade_date)
        return res
    d = trade_date
    values = [
        {
            "trade_date": d,
            "symbol": _resolve(resolver, r.symbol, d),
            "series": r.series,
            "band_kind": r.kind,
            "band_pct": r.pct,
            "raw_symbol": r.symbol,
            "file_id": fid,
        }
        for r in rows
    ]
    res.rows = _insert(conn, table_of(PriceBand), values, ("trade_date", "symbol", "series"))
    res.dates.append(d)
    return res


def _surveillance_rows(
    rows: Iterable[SurveillanceRow], d: date, fid: int, resolver: SymbolResolver | None
) -> list[dict[str, Any]]:
    return [
        {
            "trade_date": d,
            "symbol": _resolve(resolver, r.symbol, d),
            "framework": r.framework,
            "stage": r.stage,
            "raw_symbol": r.symbol,
            "file_id": fid,
        }
        for r in rows
    ]


SURV_KEYS = ("trade_date", "symbol", "framework")


def store_surveillance_snapshot(
    conn: Connection,
    asm: tuple[SourceFile, Sequence[SurveillanceRow]],
    gsm: tuple[SourceFile, Sequence[SurveillanceRow]],
    trade_date: date,
    resolver: SymbolResolver | None = None,
    *,
    replace: bool = False,
) -> IngestResult:
    """One ASM and one GSM list fetched together; together they cover ``trade_date``."""
    res = IngestResult()
    t = table_of(SurveillanceEntry)
    for part, (src, rows) in (("ASM", asm), ("GSM", gsm)):
        fid, new = _record_file(conn, src, len(rows))
        res.file_ids.append(fid)
        res.new_files += int(new)
        if not _claim(conn, Dataset.SURVEILLANCE, part, trade_date, fid, replace):
            res.already.append(trade_date)
            continue
        res.rows += _insert(conn, t, _surveillance_rows(rows, trade_date, fid, resolver), SURV_KEYS)
        if trade_date not in res.dates:
            res.dates.append(trade_date)
    return res


def store_surveillance_list(
    conn: Connection,
    src: SourceFile,
    rows: Sequence[SurveillanceRow],
    trade_date: date,
    resolver: SymbolResolver | None = None,
    *,
    replace: bool = False,
) -> IngestResult:
    """One file listing ASM and GSM together (NSE archive list); it covers ``trade_date``."""
    fid, new = _record_file(conn, src, len(rows))
    res = IngestResult([fid], int(new))
    claimed = [
        _claim(conn, Dataset.SURVEILLANCE, p, trade_date, fid, replace) for p in ("ASM", "GSM")
    ]
    if not any(claimed):
        res.already.append(trade_date)
        return res
    t = table_of(SurveillanceEntry)
    res.rows = _insert(conn, t, _surveillance_rows(rows, trade_date, fid, resolver), SURV_KEYS)
    res.dates.append(trade_date)
    return res


def store_surveillance_intervals(
    conn: Connection,
    src: SourceFile,
    intervals: Sequence[SurveillanceInterval],
    sessions: Sequence[date],
    resolver: SymbolResolver | None = None,
    *,
    replace: bool = False,
) -> IngestResult:
    """A history file declared complete for ``sessions`` (both ASM and GSM)."""
    fid, new = _record_file(conn, src, len(intervals))
    res = IngestResult([fid], int(new))
    t = table_of(SurveillanceEntry)
    for d in sorted(sessions):
        claimed = [_claim(conn, Dataset.SURVEILLANCE, p, d, fid, replace) for p in ("ASM", "GSM")]
        if not any(claimed):
            res.already.append(d)
            continue
        active = [
            SurveillanceRow(i.symbol, i.framework, i.stage)
            for i in intervals
            if i.from_date <= d and (i.to_date is None or d <= i.to_date)
        ]
        res.rows += _insert(conn, t, _surveillance_rows(active, d, fid, resolver), SURV_KEYS)
        res.dates.append(d)
    return res


# ---------------------------------------------------------------- read path


@dataclass
class ComplianceEvidence:
    covered: dict[Dataset, set[date]] = field(default_factory=dict)
    bans: dict[date, set[str]] = field(default_factory=dict)
    surveillance: dict[date, set[str]] = field(default_factory=dict)
    bands: dict[tuple[date, str], tuple[str, float | None]] = field(default_factory=dict)
    file_hashes: list[str] = field(default_factory=list)

    def is_covered(self, dataset: Dataset, day: date) -> bool:
        return day in self.covered.get(dataset, set())

    def banned(self, symbol: str, day: date) -> bool | None:
        if not self.is_covered(Dataset.FO_BAN, day):
            return None
        return symbol in self.bans.get(day, set())

    def under_surveillance(self, symbol: str, day: date) -> bool | None:
        if not self.is_covered(Dataset.SURVEILLANCE, day):
            return None
        return symbol in self.surveillance.get(day, set())

    def band(self, symbol: str, day: date) -> tuple[str, float | None] | None:
        if not self.is_covered(Dataset.PRICE_BAND, day):
            return None
        return self.bands.get((day, symbol))  # missing row in a covered list: no evidence

    def gaps(self, sessions: Iterable[date]) -> dict[str, list[date]]:
        days = sorted(sessions)
        return {ds.value: [d for d in days if not self.is_covered(ds, d)] for ds in Dataset}


def covered_dates(conn: Connection, lo: date, hi: date) -> dict[Dataset, set[date]]:
    """Dates with every part of each dataset covered."""
    cov = table_of(ComplianceCoverage)
    parts: dict[tuple[str, date], set[str]] = defaultdict(set)
    for ds, part, d in conn.execute(
        select(cov.c.dataset, cov.c.part, cov.c.trade_date).where(cov.c.trade_date.between(lo, hi))
    ):
        parts[(ds, d)].add(part)
    out: dict[Dataset, set[date]] = {ds: set() for ds in Dataset}
    for (ds, d), have in parts.items():
        dataset = Dataset(ds)
        if set(PARTS[dataset]) <= have:
            out[dataset].add(d)
    return out


def load_evidence(
    conn: Connection, lo: date, hi: date, symbols: Iterable[str] | None = None
) -> ComplianceEvidence:
    """Evidence for [lo, hi], restricted to ``symbols`` (latest symbols) when given."""
    wanted = sorted(set(symbols)) if symbols is not None else None
    ev = ComplianceEvidence(covered=covered_dates(conn, lo, hi))

    def scoped(t: Table) -> Any:
        cond = t.c.trade_date.between(lo, hi)
        return cond if wanted is None else and_(cond, t.c.symbol.in_(wanted))

    ban = table_of(FoBanEntry)
    for d, sym in conn.execute(select(ban.c.trade_date, ban.c.symbol).where(scoped(ban))):
        ev.bans.setdefault(d, set()).add(sym)
    sv = table_of(SurveillanceEntry)
    for d, sym in conn.execute(select(sv.c.trade_date, sv.c.symbol).where(scoped(sv))):
        ev.surveillance.setdefault(d, set()).add(sym)
    pb = table_of(PriceBand)
    for d, sym, kind, pct in conn.execute(
        select(pb.c.trade_date, pb.c.symbol, pb.c.band_kind, pb.c.band_pct).where(
            scoped(pb), pb.c.series == EQ_SERIES
        )
    ):
        ev.bands[(d, sym)] = (kind, float(pct) if pct is not None else None)
    cov = table_of(ComplianceCoverage)
    f = table_of(ComplianceFile)
    ev.file_hashes = sorted(
        {
            sha
            for (sha,) in conn.execute(
                select(f.c.sha256)
                .join(cov, cov.c.file_id == f.c.id)
                .where(cov.c.trade_date.between(lo, hi))
            )
        }
    )
    return ev


__all__ = [
    "EQ_SERIES",
    "LOADER_VERSION",
    "PARTS",
    "ComplianceEvidence",
    "CoverageConflict",
    "Dataset",
    "EffectiveDateError",
    "IngestResult",
    "SourceFile",
    "covered_dates",
    "load_evidence",
    "next_session",
    "session_after",
    "store_ban_list",
    "store_price_bands",
    "store_surveillance_intervals",
    "store_surveillance_list",
    "store_surveillance_snapshot",
]
