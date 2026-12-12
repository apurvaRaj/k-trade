"""Kite Connect v3 market-data adapter: instruments, historical candles, WebSocket ticks.

Formats follow https://kite.trade/docs/connect/v3/ (checked 7 Dec 2026). Credentials come
only from ALGOT_KITE_API_KEY and ALGOT_KITE_ACCESS_TOKEN (via ``algot.settings.Secrets``);
nothing here reads files or logs them.

Historical candles arrive adjusted by Kite for splits and bonuses as of the download date
(ADR-0016). Order placement is not here: that is the M4 broker adapter.
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import logging
import re
import struct
import time
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from algot.broker.marketdata import (
    AuthError,
    Candle,
    CandleResponse,
    FeedConnected,
    FeedDisconnected,
    FeedEvent,
    FeedTick,
    FeedTicks,
    InstrumentRecord,
    MarketDataError,
    RateLimitError,
    TransientError,
)
from algot.clock import IST

log = logging.getLogger(__name__)

API_ROOT = "https://api.kite.trade"
LOGIN_ROOT = "https://kite.zerodha.com/connect/login"
WS_ROOT = "wss://ws.kite.trade"
MAX_MINUTE_DAYS = 60  # Kite limit for one minute-interval request
HISTORICAL_MIN_INTERVAL_S = 0.34  # Kite allows 3 historical requests a second
RETRY_DELAYS_S = (1.0, 2.0, 4.0, 8.0, 16.0)  # waits between attempts of one GET


# ---------------------------------------------------------------- parsing (pure)


def parse_instruments_csv(text: str) -> list[InstrumentRecord]:
    out: list[InstrumentRecord] = []
    for row in csv.DictReader(io.StringIO(text)):
        expiry = row.get("expiry") or ""
        out.append(
            InstrumentRecord(
                instrument_token=int(row["instrument_token"]),
                exchange=row["exchange"],
                tradingsymbol=row["tradingsymbol"],
                name=row.get("name") or None,
                instrument_type=row["instrument_type"],
                segment=row["segment"],
                tick_size=Decimal(row["tick_size"]),
                lot_size=int(row["lot_size"]),
                expiry=date.fromisoformat(expiry) if expiry else None,
            )
        )
    return out


def _kite_ts(value: str) -> datetime:
    # "2026-12-04T09:15:00+0530"
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z")


def parse_historical(body: bytes) -> list[Candle]:
    payload = json.loads(body)
    if payload.get("status") != "success":
        raise MarketDataError(f"historical request failed: {payload.get('message')!r}")
    candles = []
    for row in payload["data"]["candles"]:
        ts, o, h, low, c, v = row[:6]
        candles.append(
            Candle(
                ts=_kite_ts(ts),
                open=Decimal(str(o)),
                high=Decimal(str(h)),
                low=Decimal(str(low)),
                close=Decimal(str(c)),
                volume=int(v),
            )
        )
    return candles


_EQ_FULL = 184
_EQ_QUOTE = 44
_LTP = 8
_IDX_QUOTE = 28
_IDX_FULL = 32
_DIVISOR = Decimal(100)  # NSE equities and indices are in paise


def _epoch(value: int) -> datetime | None:
    return datetime.fromtimestamp(value, UTC) if value else None


def _price(value: int) -> Decimal:
    return Decimal(value) / _DIVISOR


def parse_tick_packet(packet: bytes) -> FeedTick | None:
    """Decode one packet. Returns None for packet types AlgoT does not use."""
    n = len(packet)
    if n < _LTP:
        return None
    token, ltp = struct.unpack(">II", packet[:8])
    if n == _LTP:
        return FeedTick(token, _price(ltp), 0, None, None)
    if n in (_IDX_QUOTE, _IDX_FULL):
        exch = struct.unpack(">I", packet[28:32])[0] if n == _IDX_FULL else 0
        return FeedTick(token, _price(ltp), 0, _epoch(exch), None)
    if n < _EQ_QUOTE:
        return None
    volume = struct.unpack(">I", packet[16:20])[0]
    if n < _EQ_FULL:
        return FeedTick(token, _price(ltp), volume, None, None)
    last_trade, exch = struct.unpack(">I", packet[44:48])[0], struct.unpack(">I", packet[60:64])[0]
    bid_qty, bid = struct.unpack(">II", packet[64:72])
    ask_qty, ask = struct.unpack(">II", packet[124:132])
    return FeedTick(
        instrument_token=token,
        last_price=_price(ltp),
        cumulative_volume=volume,
        exchange_ts=_epoch(exch),
        last_trade_ts=_epoch(last_trade),
        best_bid=_price(bid) if bid_qty else None,
        best_ask=_price(ask) if ask_qty else None,
    )


def parse_tick_frame(frame: bytes) -> list[FeedTick]:
    """Decode one binary WebSocket message. A 1-byte message is a heartbeat."""
    if len(frame) < 2:
        return []
    (count,) = struct.unpack(">H", frame[:2])
    pos, ticks = 2, []
    for _ in range(count):
        if pos + 2 > len(frame):
            raise MarketDataError("truncated tick frame")
        (length,) = struct.unpack(">H", frame[pos : pos + 2])
        packet = frame[pos + 2 : pos + 2 + length]
        if len(packet) != length:
            raise MarketDataError("truncated tick packet")
        tick = parse_tick_packet(packet)
        if tick is not None:
            ticks.append(tick)
        pos += 2 + length
    return ticks


# ---------------------------------------------------------------- daily login (ADR-0020)

_TOKEN = re.compile(r"[A-Za-z0-9]+")


def login_url(api_key: str) -> str:
    return f"{LOGIN_ROOT}?{urlencode({'v': 3, 'api_key': api_key})}"


def parse_request_token(pasted: str) -> str:
    """The one-time request token from the redirect address, or the bare token itself."""
    pasted = pasted.strip()
    if _TOKEN.fullmatch(pasted):
        return pasted
    values = parse_qs(urlsplit(pasted).query).get("request_token", [])
    if len(values) != 1 or not _TOKEN.fullmatch(values[0]):
        raise AuthError("no request_token found; paste the whole address from the address bar")
    return values[0]


def exchange_request_token(
    api_key: str,
    api_secret: str,
    request_token: str,
    *,
    transport: httpx.BaseTransport | None = None,
    timeout_s: float = 30.0,
) -> str:
    """Swap a one-time request token for the day's access token. Never retried or logged."""
    checksum = hashlib.sha256(f"{api_key}{request_token}{api_secret}".encode()).hexdigest()
    try:
        with httpx.Client(base_url=API_ROOT, transport=transport, timeout=timeout_s) as http:
            resp = http.post(
                "/session/token",
                data={"api_key": api_key, "request_token": request_token, "checksum": checksum},
                headers={"X-Kite-Version": "3"},
            )
    except httpx.HTTPError as exc:
        raise MarketDataError(f"login request failed: {type(exc).__name__}") from exc
    if resp.status_code != 200:
        raise AuthError(
            f"Kite refused the login (HTTP {resp.status_code}); the one-time code lasts only a "
            "few minutes, so log in again, and check the API key and secret if it repeats"
        )
    try:
        token = resp.json()["data"]["access_token"]
    except (ValueError, KeyError, TypeError) as exc:
        raise MarketDataError("unexpected login response from Kite") from exc
    if not isinstance(token, str) or not _TOKEN.fullmatch(token):
        raise MarketDataError("unexpected access token format from Kite")
    return token


# ---------------------------------------------------------------- REST client


class KiteDataClient:
    """Synchronous REST client for instruments and historical candles.

    Every call is a read, so network errors, HTTP 429 and HTTP 5xx are retried after each of
    ``RETRY_DELAYS_S``; the last error is raised. A rejected login is never retried.
    """

    def __init__(
        self,
        api_key: str,
        access_token: str,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        timeout_s: float = 30.0,
    ) -> None:
        if not api_key or not access_token:
            raise AuthError("ALGOT_KITE_API_KEY and ALGOT_KITE_ACCESS_TOKEN must be set")
        self._http = httpx.Client(
            base_url=API_ROOT,
            transport=transport,
            timeout=timeout_s,
            headers={"X-Kite-Version": "3", "Authorization": f"token {api_key}:{access_token}"},
        )
        self._sleep, self._monotonic = sleep, monotonic
        self._last_hist: float | None = None

    def close(self) -> None:
        self._http.close()

    def _get(self, path: str, params: dict[str, Any] | None = None) -> bytes:
        for delay in RETRY_DELAYS_S:
            try:
                return self._get_once(path, params)
            except (RateLimitError, TransientError) as exc:
                log.warning("Kite request failed, retrying", extra={"error": str(exc)})
                self._sleep(delay)
        return self._get_once(path, params)

    def _get_once(self, path: str, params: dict[str, Any] | None) -> bytes:
        try:
            resp = self._http.get(path, params=params)
        except httpx.HTTPError as exc:
            raise TransientError(f"GET {path} failed: {type(exc).__name__}") from exc
        if resp.status_code == 429:
            raise RateLimitError(f"GET {path}: rate limited")
        if resp.status_code == 403:
            raise AuthError(f"GET {path}: access token rejected; log in again")
        if resp.status_code >= 500:
            raise TransientError(f"GET {path}: HTTP {resp.status_code}")
        if resp.status_code >= 400:
            raise MarketDataError(f"GET {path}: HTTP {resp.status_code}: {resp.text[:200]}")
        return resp.content

    def fetch_instruments(self, exchange: str) -> list[InstrumentRecord]:
        return parse_instruments_csv(self._get(f"/instruments/{exchange}").decode())

    def fetch_minute_candles(
        self, instrument_token: int, start: datetime, end: datetime
    ) -> CandleResponse:
        if (end - start).days > MAX_MINUTE_DAYS:
            raise ValueError(f"minute requests are limited to {MAX_MINUTE_DAYS} days")
        if self._last_hist is not None:
            wait = HISTORICAL_MIN_INTERVAL_S - (self._monotonic() - self._last_hist)
            if wait > 0:
                self._sleep(wait)
        fmt = "%Y-%m-%d %H:%M:%S"
        body = self._get(
            f"/instruments/historical/{instrument_token}/minute",
            {"from": start.astimezone(IST).strftime(fmt), "to": end.astimezone(IST).strftime(fmt)},
        )
        self._last_hist = self._monotonic()
        return CandleResponse(
            instrument_token=instrument_token,
            start=start,
            end=end,
            candles=parse_historical(body),
            raw_sha256=hashlib.sha256(body).hexdigest(),
        )


# ---------------------------------------------------------------- WebSocket feed


class KiteTickFeed:
    """Full-mode tick stream with reconnect and resubscribe.

    Yields FeedConnected, FeedTicks and FeedDisconnected events; the bar builder turns the
    connection events into incomplete-bar flags. Reconnects with capped exponential backoff
    until cancelled, except when Kite refuses the login: reconnecting cannot fix that, so it
    raises AuthError. ``now`` is injected so tests and replays control time.
    """

    def __init__(
        self,
        api_key: str,
        access_token: str,
        *,
        now: Callable[[], datetime],
        url: str = WS_ROOT,
        max_backoff_s: float = 30.0,
        idle_timeout_s: float = 10.0,
    ) -> None:
        if not api_key or not access_token:
            raise AuthError("ALGOT_KITE_API_KEY and ALGOT_KITE_ACCESS_TOKEN must be set")
        self._url = f"{url}?api_key={api_key}&access_token={access_token}"
        self._now = now
        self._max_backoff = max_backoff_s
        self._idle_timeout = idle_timeout_s

    async def events(self, tokens: Sequence[int]) -> AsyncIterator[FeedEvent]:
        import websockets  # imported here so research jobs do not need it loaded

        backoff = 1.0
        while True:
            try:
                async with websockets.connect(self._url, max_size=2**22) as ws:
                    await ws.send(json.dumps({"a": "subscribe", "v": list(tokens)}))
                    await ws.send(json.dumps({"a": "mode", "v": ["full", list(tokens)]}))
                    yield FeedConnected(self._now())
                    backoff = 1.0
                    while True:
                        msg = await asyncio.wait_for(ws.recv(), self._idle_timeout)
                        if isinstance(msg, bytes):
                            ticks = parse_tick_frame(msg)
                            if ticks:
                                yield FeedTicks(self._now(), ticks, msg)
                        else:
                            data = json.loads(msg)
                            if data.get("type") == "error":
                                raise MarketDataError(f"feed error: {data.get('data')!r}")
            except (OSError, TimeoutError, MarketDataError, websockets.WebSocketException) as exc:
                yield FeedDisconnected(self._now(), type(exc).__name__)
                if isinstance(exc, websockets.InvalidStatus) and (
                    exc.response.status_code in (401, 403)
                ):
                    raise AuthError("live feed: access token rejected; log in again") from exc
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, self._max_backoff)
