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
import gzip
import json
import logging
import shutil
from collections.abc import Callable, Sequence
from dataclasses import asdict
from datetime import date, datetime, timedelta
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
    """Appends feed events as NDJSON: {"t": received time, "k": kind, "b64": raw frame}.

    Recording is best effort and never touches trading: when free disk space falls under
    ``min_free_bytes`` (checked every ``check_every`` writes), or a write fails, the recorder
    closes the file, stops, and calls ``on_stop(reason)`` once. Later events are dropped.
    ``close`` only closes the file: it is called from the trading loop. Compression is a
    separate, slow step (``compress_finished_recordings``) that callers run off the event loop
    once the day is complete. One file per start (``next_part_path``): an append never joins a
    half-written last line left by a kill, and a restart never overwrites an earlier part.
    """

    def __init__(
        self,
        path: Path,
        *,
        min_free_bytes: int = 0,
        check_every: int = 1000,
        on_stop: Callable[[str], None] | None = None,
    ) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.min_free_bytes = min_free_bytes
        self.check_every = max(1, check_every)
        self.on_stop = on_stop
        self.stopped_reason: str | None = None
        self._writes = 0
        self._fh: IO[str] | None = path.open("a", encoding="utf-8")

    def write(self, event: FeedEvent) -> None:
        fh = self._fh
        if fh is None:
            return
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
        try:
            if self.min_free_bytes and self._writes % self.check_every == 0:
                free = shutil.disk_usage(self.path.parent).free
                if free < self.min_free_bytes:
                    self._stop(f"free disk {free // 2**20} MB is under the minimum")
                    return
            fh.write(json.dumps(rec) + "\n")
            self._writes += 1
        except Exception as exc:  # never reach the trading loop
            self._stop(f"write failed: {exc!r}")

    def _stop(self, reason: str) -> None:
        self.stopped_reason = reason
        log.error("tick recording stopped", extra={"reason": reason})
        self.close()
        if self.on_stop is not None:
            try:
                self.on_stop(reason)
            except Exception:  # an alert failure must never reach the trading loop
                log.exception("tick recorder stop callback failed")

    def close(self) -> None:
        fh, self._fh = self._fh, None
        if fh is None:
            return
        try:
            fh.close()
        except Exception:
            log.exception("tick recording close failed")


def compress_recording(path: Path) -> Path | None:
    """Gzip ``path`` next to itself and remove it. Returns the new path, or None on failure."""
    target = path.with_name(path.name + ".gz")
    n = 1
    while target.exists():  # never overwrite an earlier recording
        target = path.with_name(f"{path.name}.{n}.gz")
        n += 1
    tmp = target.with_name(target.name + ".tmp")
    try:
        with path.open("rb") as src, gzip.open(tmp, "wb", compresslevel=6) as dst:
            shutil.copyfileobj(src, dst)
        tmp.replace(target)
        path.unlink()
    except OSError:
        log.exception("tick recording compression failed", extra={"path": str(path)})
        tmp.unlink(missing_ok=True)
        return None
    return target


def next_part_path(ticks_dir: Path, day: date, mode: str) -> Path:
    """A path no earlier start of this day used, plain or gzipped."""
    n = 1
    while True:
        path = ticks_dir / f"{day:%Y%m%d}-{mode}.part{n}.ndjson"
        if not path.exists() and not path.with_name(path.name + ".gz").exists():
            return path
        n += 1


def compress_finished_recordings(ticks_dir: Path, *, keep: Path | None = None) -> list[Path]:
    """Gzip every ``*.ndjson`` in ``ticks_dir`` except ``keep`` (a file still open).

    Slow for a full day (about 40 s per GB): run it in a worker thread, never in the loop.
    """
    if not ticks_dir.is_dir():
        return []
    done = []
    for path in sorted(ticks_dir.glob("*.ndjson")):
        if path != keep and (target := compress_recording(path)) is not None:
            done.append(target)
    return done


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
