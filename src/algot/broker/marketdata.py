"""Broker-neutral market-data interface (M2).

The rest of AlgoT talks to market data only through these types, so research jobs and tests
run against recorded fixtures (``algot.broker.fixtures``) and Kite (``algot.broker.kite``)
interchangeably. Contract tests in ``tests/contract`` run the same checks against both.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Protocol


class MarketDataError(Exception):
    """The broker refused or failed a market-data request."""


class AuthError(MarketDataError):
    """Credentials missing, expired or rejected (Kite TokenException). Needs a fresh login."""


class RateLimitError(MarketDataError):
    """HTTP 429 from the broker."""


class TransientError(MarketDataError):
    """Network trouble or a broker-side (HTTP 5xx) failure; the same request may work later."""


@dataclass(frozen=True, slots=True)
class InstrumentRecord:
    instrument_token: int
    exchange: str
    tradingsymbol: str
    name: str | None
    instrument_type: str
    segment: str
    tick_size: Decimal
    lot_size: int
    expiry: date | None = None


@dataclass(frozen=True, slots=True)
class Candle:
    ts: datetime  # bar start, timezone-aware
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int


@dataclass(frozen=True, slots=True)
class CandleResponse:
    """One historical request and what came back, for provenance."""

    instrument_token: int
    start: datetime
    end: datetime
    candles: Sequence[Candle]
    raw_sha256: str  # hash of the response body exactly as received


@dataclass(frozen=True, slots=True)
class FeedTick:
    """A full-mode tick (exchange timestamp and depth are only in full mode)."""

    instrument_token: int
    last_price: Decimal
    cumulative_volume: int
    exchange_ts: datetime | None
    last_trade_ts: datetime | None
    best_bid: Decimal | None = None
    best_ask: Decimal | None = None


@dataclass(frozen=True, slots=True)
class FeedConnected:
    at: datetime


@dataclass(frozen=True, slots=True)
class FeedDisconnected:
    at: datetime
    reason: str


@dataclass(frozen=True, slots=True)
class FeedTicks:
    received_at: datetime
    ticks: Sequence[FeedTick]
    raw: bytes  # the binary frame, for the tick recorder


FeedEvent = FeedConnected | FeedDisconnected | FeedTicks


class MarketDataSource(Protocol):
    def fetch_instruments(self, exchange: str) -> list[InstrumentRecord]: ...

    def fetch_minute_candles(
        self, instrument_token: int, start: datetime, end: datetime
    ) -> CandleResponse: ...


class TickFeed(Protocol):
    def events(self, tokens: Sequence[int]) -> AsyncIterator[FeedEvent]: ...
