"""Kite adapter: instrument dump, historical JSON, binary ticks and the REST client."""

from __future__ import annotations

import hashlib
import struct
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from algot.broker.kite import (
    RETRY_DELAYS_S,
    KiteDataClient,
    KiteTickFeed,
    exchange_request_token,
    login_url,
    parse_historical,
    parse_instruments_csv,
    parse_request_token,
    parse_tick_frame,
    parse_tick_packet,
)
from algot.broker.marketdata import AuthError, MarketDataError, RateLimitError
from tests.kite_frames import frame, full_packet

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "kite"
TS = datetime(2026, 12, 4, 3, 45, 7, tzinfo=UTC)


def test_instrument_dump_parses() -> None:
    recs = parse_instruments_csv((FIXTURES / "instruments_NSE.csv").read_text())
    rel = next(r for r in recs if r.tradingsymbol == "RELIANCE")
    assert rel.instrument_token == 738561
    assert rel.tick_size == Decimal("0.1")
    assert rel.expiry is None
    assert {r.instrument_type for r in recs} == {"EQ", "GS"}


def test_historical_parses_timezone_aware_candles() -> None:
    candles = parse_historical((FIXTURES / "historical" / "738561.json").read_bytes())
    first = candles[0]
    assert first.ts == datetime(2026, 12, 3, 3, 45, tzinfo=UTC)
    assert first.open == Decimal("1300.0")
    assert isinstance(first.volume, int)


def test_historical_error_payload_raises() -> None:
    with pytest.raises(MarketDataError, match="bad"):
        parse_historical(b'{"status":"error","message":"bad"}')


def test_full_mode_tick_decodes_volume_exchange_time_and_depth() -> None:
    packet = full_packet(738561, "1301.35", 123_456, TS, bid="1301.3", ask="1301.4")
    tick = parse_tick_packet(packet)
    assert tick is not None
    assert tick.instrument_token == 738561
    assert tick.last_price == Decimal("1301.35")
    assert tick.cumulative_volume == 123_456
    assert tick.exchange_ts == TS.replace(microsecond=0)
    assert (tick.best_bid, tick.best_ask) == (Decimal("1301.3"), Decimal("1301.4"))


def test_frame_with_several_packets_and_other_modes() -> None:
    ltp = struct.pack(">II", 1, 10_050)
    quote = full_packet(2, "5", 7, TS)[:44]
    index_full = struct.pack(">IIIIIIII", 256265, 2_400_000, 0, 0, 0, 0, 0, int(TS.timestamp()))
    ticks = parse_tick_frame(frame(ltp, quote, index_full, full_packet(3, "9", 1, TS)))
    assert [t.instrument_token for t in ticks] == [1, 2, 256265, 3]
    assert ticks[0].last_price == Decimal("100.5")
    assert ticks[0].exchange_ts is None
    assert ticks[1].cumulative_volume == 7
    assert ticks[1].exchange_ts is None
    assert ticks[2].exchange_ts is not None


def test_heartbeat_and_odd_packets() -> None:
    assert parse_tick_frame(b"\x00") == []
    assert parse_tick_packet(b"\x00\x01") is None
    assert parse_tick_packet(b"\x00" * 30) is None
    with pytest.raises(MarketDataError, match="truncated"):
        parse_tick_frame(struct.pack(">HH", 1, 184) + b"\x00" * 10)
    with pytest.raises(MarketDataError, match="truncated"):
        parse_tick_frame(struct.pack(">H", 2) + struct.pack(">H", 8) + b"\x00" * 8)


# ---------------------------------------------------------------- REST client


def _client(handler: httpx.MockTransport, **kw: object) -> KiteDataClient:
    kw.setdefault("sleep", lambda s: None)
    return KiteDataClient("key", "tok", transport=handler, **kw)  # type: ignore[arg-type]


def test_client_sends_auth_headers_and_ist_window() -> None:
    seen: list[httpx.Request] = []

    def handle(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, content=(FIXTURES / "historical" / "738561.json").read_bytes())

    c = _client(httpx.MockTransport(handle))
    start = datetime(2026, 12, 3, 3, 45, tzinfo=UTC)
    resp = c.fetch_minute_candles(738561, start, start + timedelta(days=2))
    req = seen[0]
    assert req.headers["Authorization"] == "token key:tok"
    assert req.headers["X-Kite-Version"] == "3"
    assert req.url.path == "/instruments/historical/738561/minute"
    assert req.url.params["from"] == "2026-12-03 09:15:00"
    assert len(resp.raw_sha256) == 64
    c.close()


@pytest.mark.parametrize(
    ("status", "exc"), [(403, AuthError), (429, RateLimitError), (500, MarketDataError)]
)
def test_client_maps_http_errors(status: int, exc: type[Exception]) -> None:
    c = _client(httpx.MockTransport(lambda r: httpx.Response(status, text="no")))
    with pytest.raises(exc):
        c.fetch_instruments("NSE")


def test_client_maps_transport_errors() -> None:
    def boom(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    with pytest.raises(MarketDataError, match="ConnectError"):
        _client(httpx.MockTransport(boom)).fetch_instruments("NSE")


def test_client_throttles_historical_requests_and_limits_window() -> None:
    sleeps: list[float] = []
    ok = httpx.MockTransport(
        lambda r: httpx.Response(200, content=b'{"status":"success","data":{"candles":[]}}')
    )
    c = _client(ok, sleep=sleeps.append, monotonic=lambda: 100.0)
    start = datetime(2026, 12, 3, tzinfo=UTC)
    c.fetch_minute_candles(1, start, start + timedelta(days=1))
    c.fetch_minute_candles(1, start, start + timedelta(days=1))
    assert len(sleeps) == 1
    assert sleeps[0] > 0
    with pytest.raises(ValueError, match="60 days"):
        c.fetch_minute_candles(1, start, start + timedelta(days=61))


def test_credentials_are_required() -> None:
    with pytest.raises(AuthError):
        KiteDataClient("", "x")
    with pytest.raises(AuthError):
        KiteTickFeed("k", "", now=lambda: TS)


# ---------------------------------------------------------------- retries


@pytest.mark.parametrize("failure", [429, 500, 503, "network"])
def test_client_retries_transient_failures(failure: int | str) -> None:
    calls = 0
    sleeps: list[float] = []

    def handle(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls > 2:
            return httpx.Response(200, content=(FIXTURES / "instruments_NSE.csv").read_bytes())
        if failure == "network":
            raise httpx.ReadTimeout("slow")
        assert isinstance(failure, int)
        return httpx.Response(failure)

    c = _client(httpx.MockTransport(handle), sleep=sleeps.append)
    assert c.fetch_instruments("NSE")
    assert calls == 3
    assert sleeps == list(RETRY_DELAYS_S[:2])


@pytest.mark.parametrize(
    ("status", "attempts"), [(400, 1), (403, 1), (429, 1 + len(RETRY_DELAYS_S))]
)
def test_client_gives_up_and_never_retries_a_rejected_login(status: int, attempts: int) -> None:
    calls = 0

    def handle(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status)

    with pytest.raises(MarketDataError):
        _client(httpx.MockTransport(handle)).fetch_instruments("NSE")
    assert calls == attempts


# ---------------------------------------------------------------- daily login


def test_login_url_carries_the_api_key() -> None:
    assert login_url("key") == "https://kite.zerodha.com/connect/login?v=3&api_key=key"


@pytest.mark.parametrize(
    "pasted",
    ["req1", " req1\n", "http://127.0.0.1/?action=login&status=success&request_token=req1"],
)
def test_request_token_is_read_from_the_address(pasted: str) -> None:
    assert parse_request_token(pasted) == "req1"


@pytest.mark.parametrize(
    "pasted", ["", "http://127.0.0.1/?status=cancelled", "http://127.0.0.1/?request_token=a%0Ab"]
)
def test_address_without_a_usable_token_is_refused(pasted: str) -> None:
    with pytest.raises(AuthError, match="request_token"):
        parse_request_token(pasted)


def test_exchange_sends_the_documented_checksum() -> None:
    seen: list[httpx.Request] = []

    def handle(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"status": "success", "data": {"access_token": "day1"}})

    token = exchange_request_token("key", "sec", "req", transport=httpx.MockTransport(handle))
    assert token == "day1"
    assert (seen[0].method, seen[0].url.path) == ("POST", "/session/token")
    assert seen[0].headers["X-Kite-Version"] == "3"
    assert parse_qs(seen[0].content.decode()) == {
        "api_key": ["key"],
        "request_token": ["req"],
        "checksum": [hashlib.sha256(b"keyreqsec").hexdigest()],
    }


@pytest.mark.parametrize(
    ("response", "exc"),
    [
        (httpx.Response(403, json={"message": "expired"}), AuthError),
        (httpx.Response(200, text="not json"), MarketDataError),
        (httpx.Response(200, json={"data": {}}), MarketDataError),
        (httpx.Response(200, json={"data": {"access_token": "a\nB=1"}}), MarketDataError),
    ],
)
def test_exchange_failures_are_reported(response: httpx.Response, exc: type[Exception]) -> None:
    with pytest.raises(exc):
        exchange_request_token("k", "s", "r", transport=httpx.MockTransport(lambda r: response))


def test_exchange_network_failure() -> None:
    def boom(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    with pytest.raises(MarketDataError, match="ConnectError"):
        exchange_request_token("k", "s", "r", transport=httpx.MockTransport(boom))
