"""NSE symbol changes: resolve a symbol seen on a date to the company's latest symbol.

Source: NSE's published symbol-change list (``symbolchange.csv`` in the equities archive),
one row per change: company name, old symbol, new symbol, date the new symbol applies from.
Some copies have a header (the live file: NAME OF THE COMPANY, OLD SYMBOL, NEW SYMBOL,
EFFECTIVE DATE; older copies: SM_NAME, SM_KEY_SYMBOL, SM_NEW_SYMBOL, SM_APPLICABLE_FROM),
some do not; all three are read.

Resolution is point-in-time, because NSE reuses symbols: a symbol seen on day ``d`` follows a
change only if the change applies on or after ``d``, and the new symbol then follows only changes
that apply after that. So a symbol that was later given to another company is not merged
with it (ADR-0017).

Why symbols and not ISIN: Kite's instrument dump and the legacy F&O bhavcopy carry no ISIN,
and an Indian equity ISIN changes when the face value is split, so ISIN would split one
company at every split instead of at every rename.
"""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import Connection, select
from sqlalchemy.dialects.postgresql import insert

from algot.persistence.models import SymbolChange, table_of

SYMBOL_CHANGE_URL = "https://nsearchives.nseindia.com/content/equities/symbolchange.csv"
_DATE_FORMATS = ("%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y")
# Known header rows as (name, old symbol, new symbol, effective date). The live file on
# nsearchives (seen Dec 2026) uses the plain-English one; older copies use the SM_* one.
_HEADERS = (
    ("SM_NAME", "SM_KEY_SYMBOL", "SM_NEW_SYMBOL", "SM_APPLICABLE_FROM"),
    ("NAME OF THE COMPANY", "OLD SYMBOL", "NEW SYMBOL", "EFFECTIVE DATE"),
)


class SymbolChangeError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Change:
    old_symbol: str
    new_symbol: str
    effective_date: date
    company_name: str | None = None


def _parse_date(text: str) -> date:
    t = text.strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(t.title() if "%b" in fmt else t, fmt).date()  # noqa: DTZ007
        except ValueError:
            continue
    raise SymbolChangeError(f"unrecognised date {text!r}")


def parse_symbol_change_csv(text: str) -> list[Change]:
    """Parse NSE's symbol-change list, with or without its header row."""
    rows = [r for r in csv.reader(io.StringIO(text.lstrip("﻿"))) if any(c.strip() for c in r)]
    if not rows:
        return []
    header = [" ".join(c.split()).upper() for c in rows[0]]
    cols = next((c for c in _HEADERS if c[1] in header and c[2] in header and c[3] in header), None)
    if cols is not None:
        name_col, old_col, new_col, date_col = cols
        name_i = header.index(name_col) if name_col in header else None
        old_i, new_i, date_i = header.index(old_col), header.index(new_col), header.index(date_col)
        body = rows[1:]
    else:
        name_i, old_i, new_i, date_i = 0, 1, 2, 3
        body = rows
    out: list[Change] = []
    for r in body:
        if len(r) <= max(old_i, new_i, date_i):
            raise SymbolChangeError(f"short row in symbol-change list: {r}")
        old, new = r[old_i].strip().upper(), r[new_i].strip().upper()
        if not old or not new or old == new:
            continue
        name = r[name_i].strip() if name_i is not None and r[name_i].strip() else None
        out.append(Change(old, new, _parse_date(r[date_i]), name))
    return out


def store_symbol_changes(conn: Connection, changes: Iterable[Change], source: str) -> int:
    """Upsert changes keyed by (old symbol, effective date). Returns rows written."""
    t = table_of(SymbolChange)
    n = 0
    for c in changes:
        stmt = insert(t).values(
            old_symbol=c.old_symbol,
            new_symbol=c.new_symbol,
            effective_date=c.effective_date,
            company_name=c.company_name,
            source=source,
        )
        conn.execute(
            stmt.on_conflict_do_update(
                index_elements=["old_symbol", "effective_date"],
                set_={
                    "new_symbol": c.new_symbol,
                    "company_name": c.company_name,
                    "source": source,
                },
            )
        )
        n += 1
    return n


class SymbolResolver:
    """Point-in-time symbol resolution over a set of changes."""

    def __init__(self, changes: Iterable[Change]) -> None:
        by_old: dict[str, list[Change]] = defaultdict(list)
        for c in changes:
            by_old[c.old_symbol].append(c)
        self._by_old: Mapping[str, list[Change]] = {
            k: sorted(v, key=lambda c: c.effective_date) for k, v in by_old.items()
        }

    def current(self, symbol: str, seen_on: date) -> str:
        """The latest symbol of the company that traded as ``symbol`` on ``seen_on``."""
        # A symbol still seen on the day its change applies (a lagging file) is the old one.
        sym, d = symbol, seen_on - timedelta(days=1)
        while True:  # each hop moves to a strictly later date, so the walk always ends
            nxt = next((c for c in self._by_old.get(sym, ()) if c.effective_date > d), None)
            if nxt is None:
                return sym
            sym, d = nxt.new_symbol, nxt.effective_date

    def __len__(self) -> int:
        return sum(len(v) for v in self._by_old.values())


def load_resolver(conn: Connection) -> SymbolResolver:
    t = table_of(SymbolChange)
    return SymbolResolver(
        Change(r.old_symbol, r.new_symbol, r.effective_date, r.company_name)
        for r in conn.execute(
            select(t.c.old_symbol, t.c.new_symbol, t.c.effective_date, t.c.company_name)
        )
    )


__all__ = [
    "SYMBOL_CHANGE_URL",
    "Change",
    "SymbolChangeError",
    "SymbolResolver",
    "load_resolver",
    "parse_symbol_change_csv",
    "store_symbol_changes",
]
