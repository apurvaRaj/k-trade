"""Instrument master from Kite's daily dump (FR-01).

Keeps NSE cash equities (instrument_type EQ) and NSE indices. A token missing from today's
dump gets ``valid_to`` set to the last day it was seen; a token whose symbol changed is
updated and logged as an ``instrument_changed`` event, so history stays explainable.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import Connection, select, update
from sqlalchemy.dialects.postgresql import insert

from algot.broker.marketdata import InstrumentRecord
from algot.persistence.events import record_event
from algot.persistence.models import Instrument, table_of

INDEX_NOMINAL_TICK = Decimal("0.05")


def is_tracked(r: InstrumentRecord) -> bool:
    return r.exchange == "NSE" and (r.instrument_type == "EQ" or r.segment == "INDICES")


@dataclass(frozen=True, slots=True)
class InstrumentSyncResult:
    added: int
    updated: int
    renamed: int
    retired: int
    event_id: int


def sync_instruments(
    conn: Connection, records: Iterable[InstrumentRecord], as_of: date, now: datetime
) -> InstrumentSyncResult:
    tracked = {r.instrument_token: r for r in records if is_tracked(r)}
    t = table_of(Instrument)
    existing = {
        row.instrument_token: row
        for row in conn.execute(select(t).where(t.c.exchange == "NSE")).all()
    }
    added = updated = renamed = 0
    for token, r in tracked.items():
        values = {
            "exchange": r.exchange,
            "tradingsymbol": r.tradingsymbol,
            "name": r.name,
            "instrument_type": r.instrument_type,
            "segment": r.segment,
            # Kite lists indices with tick size 0; they are never traded, so a nominal
            # 0.05 satisfies the schema's tick_size > 0 without inventing a real tick.
            "tick_size": r.tick_size if r.tick_size > 0 else INDEX_NOMINAL_TICK,
            "lot_size": r.lot_size,
        }
        old = existing.get(token)
        if old is None:
            conn.execute(insert(t).values(instrument_token=token, valid_from=as_of, **values))
            added += 1
            continue
        if old.tradingsymbol != r.tradingsymbol:
            renamed += 1
            record_event(
                conn,
                "instrument_changed",
                {"token": token, "from": old.tradingsymbol, "to": r.tradingsymbol},
                now,
            )
        changed = any(getattr(old, k) != v for k, v in values.items()) or old.valid_to is not None
        if changed:
            conn.execute(
                update(t)
                .where(t.c.instrument_token == token)
                .values(valid_to=None, updated_at=now, **values)
            )
            updated += 1
    retired = 0
    for token, old in existing.items():
        if token not in tracked and old.valid_to is None:
            last_seen = max(old.valid_from, as_of - timedelta(days=1))
            conn.execute(
                update(t)
                .where(t.c.instrument_token == token)
                .values(valid_to=last_seen, updated_at=now)
            )
            retired += 1
    event_id = record_event(
        conn,
        "instrument_sync",
        {
            "as_of": as_of.isoformat(),
            "tracked": len(tracked),
            "added": added,
            "updated": updated,
            "renamed": renamed,
            "retired": retired,
        },
        now,
    )
    return InstrumentSyncResult(added, updated, renamed, retired, event_id)


def symbol_map(conn: Connection, exchange: str = "NSE") -> dict[str, int]:
    """Current symbol to token for cash equities (latest-valid row wins)."""
    t = table_of(Instrument)
    rows = conn.execute(
        select(t.c.tradingsymbol, t.c.instrument_token)
        .where(t.c.exchange == exchange, t.c.instrument_type == "EQ")
        .order_by(t.c.valid_to.desc().nulls_first(), t.c.valid_from.desc())
    ).all()
    out: dict[str, int] = {}
    for symbol, token in rows:
        out.setdefault(symbol, token)
    return out
