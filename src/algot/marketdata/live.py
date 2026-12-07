"""Live tick recorder and bar service (FR-03).

Feeds broker tick events into the BarBuilder, persists closed bars as ``source = 'live'``
(insert only: a live bar is never overwritten), and optionally records every raw frame so a
session can be replayed exactly and real Kite recordings become test fixtures.

M2 runs this as a standalone recorder (``algot data record``); M4 wires the same service into
the engine's event queue.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import IO, Any

from sqlalchemy import Engine
from sqlalchemy.dialects.postgresql import insert

from algot.broker.marketdata import FeedConnected, FeedDisconnected, FeedEvent, FeedTicks, TickFeed
from algot.marketdata.bars import Bar, BarBuilder, Tick
from algot.marketdata.historical import ensure_partitions
from algot.persistence.events import record_event
from algot.persistence.models import Candle1m, table_of

log = logging.getLogger(__name__)


class TickRecorder:
    """Appends feed events as NDJSON: {"t": received time, "k": kind, "b64": raw frame}."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._fh: IO[str] = path.open("a", encoding="utf-8")

    def write(self, event: FeedEvent) -> None:
        rec: dict[str, Any]
        if isinstance(event, FeedTicks):
            rec = {
                "t": event.received_at.isoformat(),
                "k": "ticks",
                "b64": base64.b64encode(event.raw).decode(),
            }
        elif isinstance(event, FeedConnected):
            rec = {"t": event.at.isoformat(), "k": "connected"}
        else:
            rec = {"t": event.at.isoformat(), "k": "disconnected", "reason": event.reason}
        self._fh.write(json.dumps(rec) + "\n")

    def close(self) -> None:
        self._fh.close()


def bar_row(bar: Bar) -> dict[str, Any]:
    return {
        "instrument_token": bar.instrument_token,
        "source": "live",
        "ts": bar.ts,
        "open": bar.open,
        "high": bar.high,
        "low": bar.low,
        "close": bar.close,
        "volume": bar.volume,
        "unattributed_volume": bar.unattributed_volume,
        "quality_flags": int(bar.flags),
        "incomplete_reason": bar.reason,
    }


def persist_live_bars(engine: Engine, bars: Sequence[Bar]) -> int:
    """Insert live bars; an existing live bar is kept as it was. Returns rows inserted."""
    if not bars:
        return 0
    day = bars[0].ts.date()
    with engine.begin() as conn:
        ensure_partitions(conn, day, max(b.ts.date() for b in bars))
        stmt = insert(table_of(Candle1m)).values([bar_row(b) for b in bars])
        result = conn.execute(stmt.on_conflict_do_nothing().returning(table_of(Candle1m).c.ts))
        inserted = len(result.all())
    if inserted < len(bars):
        log.warning("live bars already stored were kept", extra={"skipped": len(bars) - inserted})
    return inserted


class LiveBarService:
    def __init__(
        self,
        builder: BarBuilder,
        engine: Engine | None,
        now: Callable[[], datetime],
        *,
        recorder: TickRecorder | None = None,
        reset_alert_count: int = 3,
    ) -> None:
        self.builder = builder
        self.engine = engine
        self.now = now
        self.recorder = recorder
        self.reset_alert_count = reset_alert_count
        self.bars: list[Bar] = []  # every bar closed this session, in order
        self._connected = False
        self._alerted: set[int] = set()

    def handle(self, event: FeedEvent) -> list[Bar]:
        if self.recorder is not None:
            self.recorder.write(event)
        out: list[Bar] = []
        if isinstance(event, FeedConnected):
            self.builder.on_reconnect(event.at)
            self._connected = True
        elif isinstance(event, FeedDisconnected):
            self.builder.on_disconnect(event.at)
            self._connected = False
        else:
            for ft in event.ticks:
                if ft.exchange_ts is None:  # not full mode: cannot be placed in a bar
                    continue
                out += self.builder.on_tick(
                    Tick(ft.instrument_token, ft.exchange_ts, ft.last_price, ft.cumulative_volume)
                )
        out += self.builder.on_time(self.now())
        self._commit(out)
        return out

    def on_clock(self) -> list[Bar]:
        out = self.builder.on_time(self.now())
        self._commit(out)
        return out

    def _commit(self, bars: list[Bar]) -> None:
        if not bars:
            return
        bars.sort(key=lambda b: (b.ts, b.instrument_token))
        self.bars.extend(bars)
        if self.engine is not None:
            persist_live_bars(self.engine, bars)
            for token, stats in self.builder.all_stats().items():
                if stats.resets >= self.reset_alert_count and token not in self._alerted:
                    self._alerted.add(token)
                    with self.engine.begin() as conn:
                        record_event(
                            conn,
                            "bar_volume_resets",
                            {"token": token, "resets": stats.resets},
                            self.now(),
                        )

    def finish(self) -> dict[str, Any]:
        """Close the session: final bars plus a ``live_session`` event with per-token stats."""
        self.on_clock()
        summary = {
            "session_open": self.builder.session_open.isoformat(),
            "session_close": self.builder.session_close.isoformat(),
            "gaps": [[a.isoformat(), b.isoformat() if b else None] for a, b in self.builder.gaps],
            "tokens": {str(k): asdict(v) for k, v in self.builder.all_stats().items()},
            "bars": len(self.bars),
        }
        if self.engine is not None:
            with self.engine.begin() as conn:
                record_event(conn, "live_session", summary, self.now())
        if self.recorder is not None:
            self.recorder.close()
        return summary

    async def run(self, feed: TickFeed, tokens: Sequence[int], *, until: datetime) -> None:
        """Consume the feed until ``until`` (the session close plus the bar close delay)."""

        async def clock() -> None:
            while self.now() < until:
                self.on_clock()
                await asyncio.sleep(1)

        ticker = asyncio.create_task(clock())
        try:
            async for event in feed.events(tokens):
                self.handle(event)
                if self.now() >= until:
                    break
        finally:
            ticker.cancel()


def session_until(close: datetime, delay: timedelta) -> datetime:
    return close + delay + timedelta(seconds=1)
