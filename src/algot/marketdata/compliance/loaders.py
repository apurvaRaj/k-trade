"""The three compliance loaders: files on disk to provenance, coverage and entries.

Each file is loaded in its own transaction, so one bad file never blocks the others and
never leaves half its rows behind. A file that cannot be parsed, has no effective date, or
conflicts with a different file for the same date is reported as an error and claims no
date: that date stays without evidence, which the backtest treats as "not eligible".
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from dataclasses import replace as dc_replace
from datetime import date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Engine

from algot.marketdata.compliance.fetch import source_from_path
from algot.marketdata.compliance.parsers import (
    ComplianceParseError,
    parse_asm_json,
    parse_ban_list,
    parse_gsm_json,
    parse_price_bands,
    parse_reg_ind,
    parse_surveillance_intervals,
    reg_ind_file,
)
from algot.marketdata.compliance.store import (
    ComplianceEvidence,
    CoverageConflict,
    Dataset,
    EffectiveDateError,
    IngestResult,
    load_evidence,
    next_session,
    session_after,
    store_ban_list,
    store_price_bands,
    store_surveillance_intervals,
    store_surveillance_list,
    store_surveillance_snapshot,
)
from algot.marketdata.symbol_changes import load_resolver

LOAD_ERRORS = (ComplianceParseError, CoverageConflict, EffectiveDateError, OSError, ValueError)


@dataclass
class LoadReport:
    dataset: Dataset
    files: int = 0
    new_files: int = 0
    rows: int = 0
    dates: list[date] = field(default_factory=list)
    already: list[date] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def add(self, res: IngestResult) -> None:
        self.files += 1
        self.new_files += res.new_files
        self.rows += res.rows
        self.dates += res.dates
        self.already += res.already

    def as_dict(self) -> dict[str, Any]:
        return {
            "dataset": self.dataset.value,
            "files": self.files,
            "new_files": self.new_files,
            "rows": self.rows,
            "dates_claimed": len(self.dates),
            "first": min(self.dates).isoformat() if self.dates else None,
            "last": max(self.dates).isoformat() if self.dates else None,
            "already_loaded": len(self.already),
            "errors": self.errors,
        }

    def summary(self) -> str:
        span = f" {min(self.dates)}..{max(self.dates)}" if self.dates else ""
        return (
            f"{self.dataset.value}: {self.files} files ({self.new_files} new), "
            f"{len(self.dates)} dates claimed{span}, {len(self.already)} already loaded, "
            f"{self.rows} rows, {len(self.errors)} errors"
        )


def load_ban_files(
    engine: Engine,
    files: Sequence[Path],
    *,
    fetched_at: datetime | None = None,
    replace: bool = False,
) -> LoadReport:
    rep = LoadReport(Dataset.FO_BAN)
    for path in files:
        try:
            src = source_from_path(path, Dataset.FO_BAN, "nse_fo_secban", fetched_at=fetched_at)
            ban = parse_ban_list(src.content)
            with engine.begin() as conn:
                rep.add(store_ban_list(conn, src, ban, load_resolver(conn), replace=replace))
        except LOAD_ERRORS as exc:
            rep.errors.append(f"{path.name}: {exc}")
    return rep


def load_band_files(
    engine: Engine,
    files: Sequence[Path],
    sessions: Sequence[date],
    *,
    fetched_at: datetime | None = None,
    replace: bool = False,
) -> LoadReport:
    """A complete band list dated D (published after D's close) applies to the next session."""
    rep = LoadReport(Dataset.PRICE_BAND)
    for path in files:
        try:
            src = source_from_path(path, Dataset.PRICE_BAND, "nse_sec_list", fetched_at=fetched_at)
            if src.file_date is None:
                raise EffectiveDateError("no DDMMYYYY date in the file name")
            rows = parse_price_bands(src.content)
            trade_date = next_session(src.file_date, sessions)
            with engine.begin() as conn:
                res = store_price_bands(
                    conn, src, rows, trade_date, load_resolver(conn), replace=replace
                )
                rep.add(res)
        except LOAD_ERRORS as exc:
            rep.errors.append(f"{path.name}: {exc}")
    return rep


def load_surveillance_snapshot(
    engine: Engine,
    asm_path: Path,
    gsm_path: Path,
    opens: Mapping[date, datetime],
    *,
    fetched_at: datetime | None = None,
    replace: bool = False,
) -> LoadReport:
    """ASM and GSM lists fetched together apply from the first session opening after both."""
    rep = LoadReport(Dataset.SURVEILLANCE)
    try:
        asm = source_from_path(asm_path, Dataset.SURVEILLANCE, "nse_api_asm", fetched_at=fetched_at)
        gsm = source_from_path(gsm_path, Dataset.SURVEILLANCE, "nse_api_gsm", fetched_at=fetched_at)
        asm_rows, gsm_rows = parse_asm_json(asm.content), parse_gsm_json(gsm.content)
        trade_date = session_after(max(asm.fetched_at, gsm.fetched_at), opens)
        with engine.begin() as conn:
            res = store_surveillance_snapshot(
                conn,
                (asm, asm_rows),
                (gsm, gsm_rows),
                trade_date,
                load_resolver(conn),
                replace=replace,
            )
        rep.add(res)
        rep.files = 2
    except LOAD_ERRORS as exc:
        rep.errors.append(f"{asm_path.name} + {gsm_path.name}: {exc}")
    return rep


def load_reg_ind_files(
    engine: Engine,
    files: Sequence[Path],
    sessions: Sequence[date],
    *,
    fetched_at: datetime | None = None,
    replace: bool = False,
) -> LoadReport:
    """NSE archive surveillance lists: a list dated D (published after D's close, about
    20:05 IST) is complete for ASM and GSM on the next session, like a band list."""
    rep = LoadReport(Dataset.SURVEILLANCE)
    for path in files:
        try:
            info = reg_ind_file(path.name)
            if info is None:
                raise EffectiveDateError("file name is not REG1_IND<DDMMYY>.csv or REG_IND<...>")
            src = source_from_path(
                path, Dataset.SURVEILLANCE, "nse_archive_reg_ind", fetched_at=fetched_at
            )
            src = dc_replace(src, file_date=info[0])
            rows = parse_reg_ind(src.content)
            trade_date = next_session(info[0], sessions)
            with engine.begin() as conn:
                rep.add(
                    store_surveillance_list(
                        conn, src, rows, trade_date, load_resolver(conn), replace=replace
                    )
                )
        except LOAD_ERRORS as exc:
            rep.errors.append(f"{path.name}: {exc}")
    return rep


def load_surveillance_intervals(
    engine: Engine,
    path: Path,
    covers_from: date,
    covers_to: date,
    sessions: Sequence[date],
    *,
    fetched_at: datetime | None = None,
    replace: bool = False,
) -> LoadReport:
    """A surveillance history the loader is told is complete for [covers_from, covers_to]."""
    rep = LoadReport(Dataset.SURVEILLANCE)
    try:
        window = [d for d in sessions if covers_from <= d <= covers_to]
        if not window:
            raise EffectiveDateError(f"no sessions between {covers_from} and {covers_to}")
        src = source_from_path(
            path,
            Dataset.SURVEILLANCE,
            "import_intervals_csv",
            fetched_at=fetched_at,
            notes={"covers_from": covers_from.isoformat(), "covers_to": covers_to.isoformat()},
        )
        intervals = parse_surveillance_intervals(src.content)
        with engine.begin() as conn:
            res = store_surveillance_intervals(
                conn, src, intervals, window, load_resolver(conn), replace=replace
            )
        rep.add(res)
    except LOAD_ERRORS as exc:
        rep.errors.append(f"{path.name}: {exc}")
    return rep


@dataclass(frozen=True)
class CoverageReport:
    start: date
    end: date
    sessions: int
    gaps: dict[str, list[date]]

    @property
    def complete(self) -> bool:
        return not any(self.gaps.values())

    def to_markdown(self) -> str:
        lines = [
            f"# Compliance evidence coverage {self.start} to {self.end}",
            "",
            f"{self.sessions} sessions. A session without evidence for any dataset has no "
            "eligible instrument-days (fail closed, ADR-0019).",
            "",
            "| Dataset | Sessions covered | Missing | First missing |",
            "|---|---|---|---|",
        ]
        for ds, missing in self.gaps.items():
            first = missing[0].isoformat() if missing else "-"
            lines.append(f"| {ds} | {self.sessions - len(missing)} | {len(missing)} | {first} |")
        lines.append("")
        for ds, missing in self.gaps.items():
            if missing:
                lines.append(f"- {ds} missing: " + ", ".join(d.isoformat() for d in missing))
        return "\n".join(lines) + "\n"


def coverage_report(engine: Engine, sessions: Sequence[date]) -> CoverageReport:
    days = sorted(sessions)
    if not days:
        raise EffectiveDateError("no sessions in the requested range")
    with engine.connect() as conn:
        ev: ComplianceEvidence = load_evidence(conn, days[0], days[-1], symbols=[])
    return CoverageReport(days[0], days[-1], len(days), ev.gaps(days))


__all__ = [
    "CoverageReport",
    "LoadReport",
    "coverage_report",
    "load_ban_files",
    "load_band_files",
    "load_reg_ind_files",
    "load_surveillance_intervals",
    "load_surveillance_snapshot",
]
