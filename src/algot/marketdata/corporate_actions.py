"""Splits and bonuses, and the research-time price and volume adjustment.

Ratios are stored as "ratio_from shares become ratio_to shares":
bonus 1:1 is 1 -> 2, bonus 3:2 is 2 -> 5, a face-value split from Rs 10 to Rs 2 is 2 -> 10.
Before the ex-date, prices are multiplied by from/to and volumes by to/from.

Kite delivers historical candles already adjusted for splits and bonuses as of the download
date (ADR-0016). So a stored bar needs only the actions whose ex-date is after both its own
date and the date it was last downloaded. Live bars are raw: they need every later action.
Executions and live decisions always use raw prices.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Connection
from sqlalchemy.dialects.postgresql import insert

from algot.clock import IST
from algot.marketdata.symbol_changes import SymbolResolver
from algot.persistence.models import CorporateAction

_BONUS = re.compile(r"\bbonus\b[^0-9]*(\d+)\s*:\s*(\d+)", re.I)
_SPLIT = re.compile(
    r"split.*?(?:rs\.?|re\.?|₹)?\s*(\d+(?:\.\d+)?)\s*/?-?.*?\bto\b.*?(?:rs\.?|re\.?|₹)?\s*"
    r"(\d+(?:\.\d+)?)",
    re.I,
)


@dataclass(frozen=True, slots=True)
class Action:
    symbol: str
    ex_date: date
    action_type: str  # SPLIT or BONUS
    ratio_from: Decimal
    ratio_to: Decimal


def parse_purpose(purpose: str) -> list[tuple[str, Decimal, Decimal]]:
    """Split and bonus terms in an NSE 'PURPOSE' text. Other purposes give nothing."""
    out: list[tuple[str, Decimal, Decimal]] = []
    if m := _BONUS.search(purpose):
        new, held = Decimal(m.group(1)), Decimal(m.group(2))
        if new > 0 and held > 0:
            out.append(("BONUS", held, held + new))
    if "split" in purpose.lower() and (m := _SPLIT.search(purpose)):
        old_fv, new_fv = Decimal(m.group(1)), Decimal(m.group(2))
        if old_fv > new_fv > 0:
            out.append(("SPLIT", new_fv, old_fv))
    return out


def parse_nse_corporate_actions_csv(text: str) -> list[Action]:
    """Parse NSE's corporate-actions CSV export (columns SYMBOL, SERIES, PURPOSE, EX-DATE)."""
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    out: list[Action] = []
    for raw in reader:
        row = {(k or "").strip().upper(): (v or "").strip() for k, v in raw.items()}
        if row.get("SERIES", "EQ") not in ("EQ", "BE", ""):
            continue
        ex = row.get("EX-DATE", "")
        if not ex or ex == "-":
            continue
        ex_date = datetime.strptime(ex, "%d-%b-%Y").date()  # noqa: DTZ007 - a date
        for kind, frm, to in parse_purpose(row.get("PURPOSE", "")):
            out.append(Action(row["SYMBOL"], ex_date, kind, frm, to))
    return out


def store_actions(
    conn: Connection,
    actions: Iterable[Action],
    symbol_to_token: Mapping[str, int],
    source: str,
    resolver: SymbolResolver | None = None,
) -> list[str]:
    """Upsert actions. Returns symbols with no Kite instrument (not stored).

    An action filed under a symbol the company has since changed is resolved to the latest
    symbol before it is mapped to a Kite instrument.
    """
    unmapped: set[str] = set()
    for a in actions:
        symbol = resolver.current(a.symbol, a.ex_date) if resolver else a.symbol
        token = symbol_to_token.get(symbol)
        if token is None:
            unmapped.add(a.symbol)
            continue
        stmt = insert(CorporateAction).values(
            instrument_token=token,
            ex_date=a.ex_date,
            action_type=a.action_type,
            ratio_from=a.ratio_from,
            ratio_to=a.ratio_to,
            source=source,
        )
        conn.execute(
            stmt.on_conflict_do_update(
                index_elements=["instrument_token", "ex_date", "action_type"],
                set_={"ratio_from": a.ratio_from, "ratio_to": a.ratio_to, "source": source},
            )
        )
    return sorted(unmapped)


@dataclass(frozen=True, slots=True)
class Factor:
    price: Decimal
    volume: Decimal


def adjustment_factor(
    actions: Sequence[tuple[date, Decimal, Decimal]], bar_date: date, adjusted_as_of: date
) -> Factor:
    """Factor for one bar. ``actions`` holds (ex_date, ratio_from, ratio_to) for its instrument.

    ``adjusted_as_of`` is the date the bar's values were last downloaded from Kite (for live
    bars, the bar's own date: they are raw).
    """
    after = max(bar_date, adjusted_as_of)
    price, volume = Decimal(1), Decimal(1)
    for ex_date, frm, to in actions:
        if ex_date > after:
            price *= frm / to
            volume *= to / frm
    return Factor(price, volume)


def adjusted_as_of(source: str, ts: datetime, ingested_at: datetime) -> date:
    if source == "live":
        return ts.astimezone(IST).date()
    return ingested_at.astimezone(IST).date()
