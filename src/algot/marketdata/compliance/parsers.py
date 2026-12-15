"""Parsers for NSE compliance files: F&O ban lists, price-band lists, ASM/GSM lists.

Every parser fails closed: a file whose layout it does not recognise raises
``ComplianceParseError`` instead of returning an empty list, because an empty list would read
as "nothing banned / nothing under surveillance" for that date.

Layouts (checked against public descriptions on 11 Dec 2026; confirm on the first real run,
docs/compliance.md):

- F&O ban: ``fo_secban_DDMMYYYY.csv``. First line ``Securities in Ban For Trade Date
  DD-MON-YYYY:``, then ``n,SYMBOL`` rows; no rows (or ``NIL``) means nothing is banned.
- Price bands: ``sec_list_DDMMYYYY.csv`` (NSE "CM - Price Band complete list"), columns
  ``Symbol,Series,Security Name,Band,Remarks``; Band is a percentage or ``No Band``.
- ASM: ``/api/reportASM`` JSON, ``{"longterm": {"data": [...]}, "shortterm": {"data": [...]}}``.
- GSM: ``/api/reportGSM`` JSON, a list of rows (or ``{"data": [...]}``) with ``symbol`` and
  ``gsmStage``.
- NSE archive surveillance list: ``REG1_IND<DDMMYY>.csv`` (and the older name
  ``REG_IND<DDMMYY>.csv``) from ``nsearchives.nseindia.com/content/cm/``, one row per symbol
  with columns Symbol, GSM, Long Term ASM, Short Term ASM, IRP, ESM and a column for
  derivative contracts leaving F&O. ``100`` or blank means "not in that framework"; any other
  value is the stage. Only the GSM, ASM and ESM columns are read (docs/compliance.md).
- Surveillance intervals (backfill): our own CSV, ``symbol,framework,stage,from_date,
  to_date,source_ref``, for history rebuilt from NSE circulars or bought from a vendor.
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

FRAMEWORKS = ("ASM_LT", "ASM_ST", "ASM_IBC", "GSM", "ESM", "OTHER")
_BAN_HEADER = re.compile(r"trade\s+date\s*[:\-]?\s*(\d{1,2}-[A-Za-z]{3}-\d{4})", re.IGNORECASE)
_BAN_ROW = re.compile(r"^\s*\d+\s*,\s*([A-Za-z0-9&\-_.]+)\s*,?\s*$")
_NIL = re.compile(r"^\s*(nil|none|no securities.*)\s*$", re.IGNORECASE)
_FILE_DATE = re.compile(r"(\d{2})(\d{2})(\d{4})")
_REG_IND_NAME = re.compile(r"^REG(1?)_IND(\d{2})(\d{2})(\d{2})\.csv$", re.IGNORECASE)


class ComplianceParseError(Exception):
    pass


def _text(content: bytes) -> str:
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ComplianceParseError(f"not UTF-8 text: {exc}") from exc


def file_date_from_name(name: str) -> date | None:
    """The DDMMYYYY date in an NSE archive file name, if any."""
    m = _FILE_DATE.search(name)
    if m is None:
        return None
    try:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    except ValueError:
        return None


# ---------------------------------------------------------------- F&O ban list


@dataclass(frozen=True, slots=True)
class BanList:
    trade_date: date
    symbols: tuple[str, ...]


def parse_ban_list(content: bytes) -> BanList:
    trade_date: date | None = None
    symbols: list[str] = []
    for raw in _text(content).splitlines():
        line = raw.strip().strip('"')
        if not line or set(line) <= {","}:
            continue
        if trade_date is None:
            m = _BAN_HEADER.search(line)
            if m is None:
                raise ComplianceParseError(f"ban list has no trade-date header: {line[:60]!r}")
            trade_date = datetime.strptime(m.group(1).title(), "%d-%b-%Y").date()  # noqa: DTZ007
            tail = line[m.end() :].strip(" :,")
            if tail and not _NIL.match(tail):
                raise ComplianceParseError(f"unexpected text after the header: {tail!r}")
            continue
        if _NIL.match(line):
            continue
        row = _BAN_ROW.match(line)
        if row is None:
            raise ComplianceParseError(f"unrecognised ban-list row: {line[:60]!r}")
        sym = row.group(1).upper()
        if sym not in symbols:
            symbols.append(sym)
    if trade_date is None:
        raise ComplianceParseError("empty ban-list file")
    return BanList(trade_date, tuple(symbols))


# ---------------------------------------------------------------- price bands


@dataclass(frozen=True, slots=True)
class BandRow:
    symbol: str
    series: str
    kind: str  # FIXED or DYNAMIC
    pct: Decimal | None


def parse_price_bands(content: bytes) -> list[BandRow]:
    reader = csv.DictReader(io.StringIO(_text(content)))
    fields = {(f or "").strip().upper(): f for f in reader.fieldnames or []}
    missing = {"SYMBOL", "SERIES", "BAND"} - set(fields)
    if missing:
        raise ComplianceParseError(f"price-band list lacks columns {sorted(missing)}")
    out: list[BandRow] = []
    seen: set[tuple[str, str]] = set()
    for row in reader:
        sym = (row.get(fields["SYMBOL"]) or "").strip().upper()
        series = (row.get(fields["SERIES"]) or "").strip().upper()
        band = (row.get(fields["BAND"]) or "").strip()
        if not sym and not series and not band:
            continue
        if not sym or not series:
            raise ComplianceParseError(f"price-band row without symbol or series: {row}")
        if band.lower().replace(" ", "") == "noband":
            kind, pct = "DYNAMIC", None
        else:
            try:
                pct = Decimal(band.rstrip("%").strip())
            except InvalidOperation as exc:
                raise ComplianceParseError(f"unrecognised band {band!r} for {sym}") from exc
            if not 0 < pct <= 100:
                raise ComplianceParseError(f"band {band!r} out of range for {sym}")
            kind = "FIXED"
        if (sym, series) in seen:
            raise ComplianceParseError(f"duplicate price-band row for {sym} {series}")
        seen.add((sym, series))
        out.append(BandRow(sym, series, kind, pct))
    if not out:
        raise ComplianceParseError("price-band list has no rows (a complete list never is empty)")
    return out


# ---------------------------------------------------------------- ASM and GSM


@dataclass(frozen=True, slots=True)
class SurveillanceRow:
    symbol: str
    framework: str
    stage: str | None


def _json(content: bytes) -> Any:
    try:
        return json.loads(_text(content))
    except json.JSONDecodeError as exc:
        raise ComplianceParseError(f"not JSON: {exc}") from exc


def _rows(block: Any, what: str) -> list[dict[str, Any]]:
    if isinstance(block, dict) and "data" in block:
        block = block["data"]
    if not isinstance(block, list) or not all(isinstance(r, dict) for r in block):
        raise ComplianceParseError(f"{what}: expected a list of rows")
    return block


def _symbol(row: dict[str, Any], what: str) -> str:
    sym = str(row.get("symbol") or "").strip().upper()
    if not sym:
        raise ComplianceParseError(f"{what}: row without a symbol: {str(row)[:80]}")
    return sym


def _stage(row: dict[str, Any], *keys: str) -> str | None:
    for k in keys:
        v = row.get(k)
        if v not in (None, ""):
            return str(v).strip()
    return None


def parse_asm_json(content: bytes) -> list[SurveillanceRow]:
    data = _json(content)
    if not isinstance(data, dict) or not {"longterm", "shortterm"} <= set(data):
        raise ComplianceParseError("ASM report must have 'longterm' and 'shortterm' lists")
    out: list[SurveillanceRow] = []
    for key, framework in (("longterm", "ASM_LT"), ("shortterm", "ASM_ST")):
        for row in _rows(data[key], f"ASM {key}"):
            stage = _stage(row, "asmSurvIndicator", "asmStage", "stage")
            out.append(SurveillanceRow(_symbol(row, f"ASM {key}"), framework, stage))
    return out


def parse_gsm_json(content: bytes) -> list[SurveillanceRow]:
    rows = _rows(_json(content), "GSM report")
    return [
        SurveillanceRow(_symbol(r, "GSM"), "GSM", _stage(r, "gsmStage", "survDesc", "stage"))
        for r in rows
    ]


def reg_ind_file(name: str) -> tuple[date, bool] | None:
    """(file date, is REG1_IND) for an NSE archive surveillance file name, else None."""
    m = _REG_IND_NAME.match(name)
    if m is None:
        return None
    try:
        d = date(2000 + int(m.group(4)), int(m.group(3)), int(m.group(2)))
    except ValueError:
        return None
    return d, m.group(1) == "1"


def _norm(name: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", name.lower()).split())


def _asm(h: str) -> bool:
    return "asm" in h.split() or "additional surveillance" in h


# Framework columns read from the archive file, matched on the normalised header (lower case,
# words only), e.g. "GSM", "Long Term ASM", "Short_Term_ASM", "ESM", or the short headers
# "LTASM" and "STASM" (REG1_IND171224.csv, 18 Dec 2024). IRP and the F&O-exit column are not
# read (docs/compliance.md, "please confirm").
_REG_IND_COLUMNS: tuple[tuple[str, Callable[[str], bool]], ...] = (
    ("GSM", lambda h: "gsm" in h.split() or "graded surveillance" in h),
    ("ASM_LT", lambda h: (_asm(h) and "long" in h.split()) or "ltasm" in h.split()),
    ("ASM_ST", lambda h: (_asm(h) and "short" in h.split()) or "stasm" in h.split()),
    ("ESM", lambda h: "esm" in h.split() or "enhanced surveillance" in h),
)
REG_IND_NOT_LISTED = Decimal(100)
# Spreadsheet error values NSE's files sometimes carry (e.g. a "#N/A" row from a lookup).
_EXCEL_ERROR = re.compile(r"^#(N/A|REF!|VALUE!|NAME\?|DIV/0!|NULL!|NUM!)$", re.IGNORECASE)


def _is_excel_error(value: str) -> bool:
    return _EXCEL_ERROR.match(value.strip()) is not None


def _reg_ind_stage(value: str) -> str | None:
    v = value.strip()
    if not v:
        return None
    try:
        if Decimal(v) == REG_IND_NOT_LISTED:
            return None
    except InvalidOperation:
        pass  # a non-numeric marker: treat as listed (fail closed)
    return v


def parse_reg_ind(content: bytes) -> list[SurveillanceRow]:
    """NSE archive surveillance list: one row per symbol and framework the symbol is in."""
    reader = csv.DictReader(io.StringIO(_text(content)))
    headers = [f for f in reader.fieldnames or [] if f is not None]
    by_norm = {_norm(f): f for f in headers}
    if "symbol" not in by_norm:
        raise ComplianceParseError("surveillance list lacks a Symbol column")
    cols: list[tuple[str, str]] = []
    for framework, match in _REG_IND_COLUMNS:
        found = [orig for h, orig in by_norm.items() if match(h)]
        if len(found) != 1:
            raise ComplianceParseError(
                f"surveillance list needs exactly one {framework} column, found {found}"
            )
        cols.append((framework, found[0]))
    sym_col = by_norm["symbol"]
    out: list[SurveillanceRow] = []
    symbols = 0
    for n, row in enumerate(reader, start=2):
        if not any((v or "").strip() for v in row.values() if isinstance(v, str)):
            continue
        sym = (row.get(sym_col) or "").strip().upper()
        if not sym or _is_excel_error(sym):
            # Filler rows after the real ones (NSE's REG_IND080224/090224.csv end with blank
            # rows and rows whose only value is "#N/A") are skipped only when every cell is
            # blank or a spreadsheet error. Any other data without a symbol fails the file.
            cells = [v.strip() for v in row.values() if isinstance(v, str) and v.strip()]
            if any(not _is_excel_error(v) for v in cells):
                what = "without a symbol" if not sym else f"with symbol {sym!r}"
                raise ComplianceParseError(f"line {n}: surveillance row {what}: {cells[:8]}")
            continue
        symbols += 1
        for framework, col in cols:
            stage = _reg_ind_stage(row.get(col) or "")
            if stage is not None:
                out.append(SurveillanceRow(sym, framework, stage))
    if symbols == 0:
        raise ComplianceParseError("surveillance list has no rows (a complete list never is empty)")
    return out


@dataclass(frozen=True, slots=True)
class SurveillanceInterval:
    symbol: str
    framework: str
    stage: str | None
    from_date: date
    to_date: date | None  # None: still in force at the end of the covered window
    source_ref: str


INTERVAL_COLUMNS = ("symbol", "framework", "stage", "from_date", "to_date", "source_ref")


def parse_surveillance_intervals(content: bytes) -> list[SurveillanceInterval]:
    reader = csv.DictReader(io.StringIO(_text(content)))
    fields = [(f or "").strip().lower() for f in reader.fieldnames or []]
    if fields[: len(INTERVAL_COLUMNS)] != list(INTERVAL_COLUMNS):
        raise ComplianceParseError(f"interval CSV columns must be {','.join(INTERVAL_COLUMNS)}")
    out: list[SurveillanceInterval] = []
    for n, raw in enumerate(reader, start=2):
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
        if not any(row.values()):
            continue
        fw = row["framework"].upper()
        if fw not in FRAMEWORKS:
            raise ComplianceParseError(f"line {n}: framework {fw!r} not in {FRAMEWORKS}")
        try:
            start = date.fromisoformat(row["from_date"])
            end = date.fromisoformat(row["to_date"]) if row["to_date"] else None
        except ValueError as exc:
            raise ComplianceParseError(f"line {n}: dates must be YYYY-MM-DD") from exc
        if end is not None and end < start:
            raise ComplianceParseError(f"line {n}: to_date before from_date")
        if not row["symbol"] or not row["source_ref"]:
            raise ComplianceParseError(f"line {n}: symbol and source_ref are required")
        out.append(
            SurveillanceInterval(
                row["symbol"].upper(), fw, row["stage"] or None, start, end, row["source_ref"]
            )
        )
    return out


__all__ = [
    "FRAMEWORKS",
    "INTERVAL_COLUMNS",
    "REG_IND_NOT_LISTED",
    "BanList",
    "BandRow",
    "ComplianceParseError",
    "SurveillanceInterval",
    "SurveillanceRow",
    "file_date_from_name",
    "parse_asm_json",
    "parse_ban_list",
    "parse_gsm_json",
    "parse_price_bands",
    "parse_reg_ind",
    "parse_surveillance_intervals",
    "reg_ind_file",
]
