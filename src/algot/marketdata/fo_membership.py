"""Point-in-time F&O eligibility from NSE derivatives bhavcopies (FR-02, addendum P0-08).

Evidence: a stock is F&O-eligible on a date if the NSE F&O bhavcopy for that date lists a
stock future on it. Two file formats exist:

- legacy (to 5 Jul 2024): ``fo<DD><MON><YYYY>bhav.csv`` with INSTRUMENT = FUTSTK and SYMBOL;
- UDiFF (from 8 Jul 2024): ``BhavCopy_NSE_FO_0_0_0_<YYYYMMDD>_F_0000.csv`` with
  FinInstrmTp = STF and TckrSymb.

Periods are built only from days with a file. A trading day with no file splits the period,
so membership on that day cannot be established and the instrument-day is excluded later,
never assumed (addendum P0-08). Each day's symbols are first resolved to the company's latest
symbol through NSE's symbol-change list, so a rename does not split one company into two
members. Symbols with no Kite instrument (typically delisted) are kept with a NULL token for
the survivorship report (ADR-0017).
"""

from __future__ import annotations

import csv
import io
import time
import zipfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import httpx
from sqlalchemy import Connection, delete
from sqlalchemy.dialects.postgresql import insert

from algot.marketdata.symbol_changes import SymbolResolver
from algot.persistence.models import FoMembership

SOURCE = "nse_fo_bhavcopy"
UDIFF_START = date(2024, 7, 8)
ARCHIVE_ROOT = "https://nsearchives.nseindia.com"
# Pause between archive requests. Unpaced, NSE answered 403 after about 490 requests
# (first real run, Dec 2026); 1.5 s keeps a 2.5-year download to about 15 minutes.
DOWNLOAD_DELAY_S = 1.5


class BhavcopyError(Exception):
    pass


def _read_text(content: bytes) -> str:
    if content[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
            if len(names) != 1:
                raise BhavcopyError(f"expected one CSV in the zip, found {names}")
            content = zf.read(names[0])
    return content.decode("utf-8-sig")


def parse_fo_bhavcopy(content: bytes) -> tuple[date, set[str]]:
    """Return the trade date and the symbols with a stock future in one F&O bhavcopy."""
    reader = csv.DictReader(io.StringIO(_read_text(content)))
    fields = {f.strip() for f in reader.fieldnames or []}
    symbols: set[str] = set()
    dates: set[date] = set()
    if {"FinInstrmTp", "TckrSymb", "TradDt"} <= fields:
        for row in reader:
            row = {k.strip(): (v or "").strip() for k, v in row.items() if k}
            dates.add(date.fromisoformat(row["TradDt"]))
            if row["FinInstrmTp"] == "STF":
                symbols.add(row["TckrSymb"])
    elif {"INSTRUMENT", "SYMBOL", "TIMESTAMP"} <= fields:
        for row in reader:
            row = {k.strip(): (v or "").strip() for k, v in row.items() if k}
            stamp = datetime.strptime(row["TIMESTAMP"], "%d-%b-%Y")  # noqa: DTZ007 - a date
            dates.add(stamp.date())
            if row["INSTRUMENT"] == "FUTSTK":
                symbols.add(row["SYMBOL"])
    else:
        raise BhavcopyError(f"unrecognised F&O bhavcopy columns: {sorted(fields)[:8]}")
    if len(dates) != 1:
        raise BhavcopyError(f"bhavcopy must cover exactly one trade date, found {sorted(dates)}")
    return dates.pop(), symbols


@dataclass(frozen=True, slots=True)
class Period:
    symbol: str
    from_date: date
    to_date: date


def build_periods(daily: Mapping[date, set[str]], trading_days: Sequence[date]) -> list[Period]:
    """Collapse daily evidence into periods over consecutive trading days with evidence."""
    open_from: dict[str, date] = {}
    last_day: dict[str, date] = {}
    out: list[Period] = []
    for d in sorted(trading_days):
        members = daily.get(d)
        if members is None:  # no file: no evidence either way, close every open period
            for sym, start in open_from.items():
                out.append(Period(sym, start, last_day[sym]))
            open_from.clear()
            continue
        for sym in list(open_from):
            if sym not in members:
                out.append(Period(sym, open_from.pop(sym), last_day[sym]))
        for sym in members:
            open_from.setdefault(sym, d)
            last_day[sym] = d
    for sym, start in open_from.items():
        out.append(Period(sym, start, last_day[sym]))
    return sorted(out, key=lambda p: (p.symbol, p.from_date))


def resolve_daily(
    daily: Mapping[date, set[str]], resolver: SymbolResolver | None
) -> tuple[dict[date, set[str]], dict[str, str]]:
    """Each day's symbols as the company's latest symbol, and the renames that were applied."""
    if resolver is None:
        return {d: set(s) for d, s in daily.items()}, {}
    out: dict[date, set[str]] = {}
    renamed: dict[str, str] = {}
    for d, symbols in daily.items():
        resolved = set()
        for sym in symbols:
            cur = resolver.current(sym, d)
            if cur != sym:
                renamed[sym] = cur
            resolved.add(cur)
        out[d] = resolved
    return out, renamed


@dataclass(frozen=True, slots=True)
class MembershipResult:
    periods: int
    symbols: int
    unmapped_symbols: list[str]
    days_with_evidence: int
    days_without_evidence: list[date]
    renamed: dict[str, str]  # symbol seen in a bhavcopy -> the company's latest symbol


def store_membership(
    conn: Connection,
    daily: Mapping[date, set[str]],
    trading_days: Sequence[date],
    symbol_to_token: Mapping[str, int],
    resolver: SymbolResolver | None = None,
) -> MembershipResult:
    """Replace this source's membership rows with periods rebuilt from all the evidence."""
    resolved, renamed = resolve_daily(daily, resolver)
    periods = build_periods(resolved, trading_days)
    conn.execute(delete(FoMembership).where(FoMembership.source == SOURCE))
    if periods:
        conn.execute(
            insert(FoMembership),
            [
                {
                    "tradingsymbol": p.symbol,
                    "instrument_token": symbol_to_token.get(p.symbol),
                    "from_date": p.from_date,
                    "to_date": p.to_date,
                    "source": SOURCE,
                }
                for p in periods
            ],
        )
    symbols = {p.symbol for p in periods}
    return MembershipResult(
        periods=len(periods),
        symbols=len(symbols),
        unmapped_symbols=sorted(s for s in symbols if s not in symbol_to_token),
        days_with_evidence=sum(1 for d in trading_days if d in daily),
        days_without_evidence=[d for d in trading_days if d not in daily],
        renamed=dict(sorted(renamed.items())),
    )


def load_bhavcopy_dir(directory: Path) -> dict[date, set[str]]:
    daily: dict[date, set[str]] = {}
    for path in sorted(directory.iterdir()):
        if path.suffix.lower() not in (".csv", ".zip"):
            continue
        d, symbols = parse_fo_bhavcopy(path.read_bytes())
        daily[d] = symbols
    return daily


def bhavcopy_url(d: date) -> str:
    if d >= UDIFF_START:
        return f"{ARCHIVE_ROOT}/content/fo/BhavCopy_NSE_FO_0_0_0_{d:%Y%m%d}_F_0000.csv.zip"
    mon = d.strftime("%b").upper()
    name = f"fo{d:%d}{mon}{d:%Y}bhav.csv.zip"
    return f"{ARCHIVE_ROOT}/content/historical/DERIVATIVES/{d:%Y}/{mon}/{name}"


@dataclass(frozen=True, slots=True)
class DownloadResult:
    """What a download run did. ``stopped`` is set when NSE refused or failed a request; the
    files already saved are kept, and a rerun skips them and resumes from ``stopped_on``."""

    downloaded: int
    missing: list[date]
    stopped: str | None = None
    stopped_on: date | None = None


def download_bhavcopies(
    days: Iterable[date],
    dest: Path,
    *,
    client: httpx.Client | None = None,
    delay: float = DOWNLOAD_DELAY_S,
    sleep: Callable[[float], None] = time.sleep,
) -> DownloadResult:
    """Download missing bhavcopies into ``dest``, ``delay`` seconds apart.

    NSE's archive answers 403 after a few hundred quick requests, so requests are paced, and
    the first refusal (or any other HTTP or network error) ends the run without raising:
    the result reports how far it got.
    """
    dest.mkdir(parents=True, exist_ok=True)
    own = client is None
    http = client or httpx.Client(
        timeout=30, headers={"User-Agent": "Mozilla/5.0", "Accept": "*/*"}, follow_redirects=True
    )
    missing: list[date] = []
    downloaded = 0
    requested = False
    try:
        for d in days:
            target = dest / f"fo_{d:%Y%m%d}.zip"
            if target.exists():
                continue
            if requested and delay > 0:
                sleep(delay)
            requested = True
            try:
                resp = http.get(bhavcopy_url(d))
            except httpx.HTTPError as exc:
                return DownloadResult(downloaded, missing, f"{type(exc).__name__}: {exc}", d)
            if resp.status_code == 404:
                missing.append(d)
                continue
            if resp.status_code != 200:
                return DownloadResult(downloaded, missing, f"HTTP {resp.status_code}", d)
            target.write_bytes(resp.content)
            downloaded += 1
    finally:
        if own:
            http.close()
    return DownloadResult(downloaded, missing)
