"""Recorded-fixture market data: the same interface as Kite, read from files.

Layout of a fixture directory:

- ``instruments_<EXCHANGE>.csv``: a Kite instrument dump;
- ``historical/<token>.json``: a Kite historical response holding every candle for that
  token; requests return the candles inside [start, end];
- tick recordings (``*.ndjson``) written by ``algot.marketdata.recorder.TickRecorder``.

Fixtures are how M2 is tested before Kite credentials exist. Once they do, ``algot data
record`` and the recorder produce real recordings in the same format.
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import json
from collections.abc import AsyncIterator, Sequence
from datetime import datetime
from pathlib import Path

from algot.broker.kite import parse_historical, parse_instruments_csv, parse_tick_frame
from algot.broker.marketdata import (
    CandleResponse,
    FeedConnected,
    FeedDisconnected,
    FeedEvent,
    FeedTicks,
    InstrumentRecord,
    MarketDataError,
)


class FixtureMarketData:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.requests: list[tuple[int, datetime, datetime]] = []

    def fetch_instruments(self, exchange: str) -> list[InstrumentRecord]:
        path = self.root / f"instruments_{exchange}.csv"
        if not path.exists():
            raise MarketDataError(f"no instrument fixture for {exchange}")
        return parse_instruments_csv(path.read_text(encoding="utf-8"))

    def fetch_minute_candles(
        self, instrument_token: int, start: datetime, end: datetime
    ) -> CandleResponse:
        self.requests.append((instrument_token, start, end))
        path = self.root / "historical" / f"{instrument_token}.json"
        body = path.read_bytes() if path.exists() else b'{"status":"success","data":{"candles":[]}}'
        candles = [c for c in parse_historical(body) if start <= c.ts <= end]
        digest = hashlib.sha256(body + f"|{start.isoformat()}|{end.isoformat()}".encode())
        return CandleResponse(instrument_token, start, end, candles, digest.hexdigest())


class RecordedTickFeed:
    """Replays a tick recording as feed events (no real-time pacing)."""

    def __init__(self, path: Path) -> None:
        self.path = path

    async def events(self, tokens: Sequence[int]) -> AsyncIterator[FeedEvent]:
        wanted = set(tokens)
        if self.path.suffix == ".gz":  # compressed by the engine after the session
            text = gzip.decompress(self.path.read_bytes()).decode("utf-8")
        else:
            text = self.path.read_text(encoding="utf-8")
        lines = [ln for ln in text.splitlines() if ln.strip()]
        for i, line in enumerate(lines):
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                if i == len(lines) - 1:  # a kill can leave one half-written last line
                    break
                raise
            at = datetime.fromisoformat(rec["t"])
            kind = rec["k"]
            if kind == "connected":
                yield FeedConnected(at)
            elif kind == "disconnected":
                yield FeedDisconnected(at, rec.get("reason", ""))
            else:
                raw = base64.b64decode(rec["b64"])
                ticks = [t for t in parse_tick_frame(raw) if t.instrument_token in wanted]
                if ticks:
                    yield FeedTicks(at, ticks, raw)
            await asyncio.sleep(0)
