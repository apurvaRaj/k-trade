"""One contract, two implementations: recorded fixtures and the Kite client.

The Kite client runs against an HTTP transport that serves the same fixture files in Kite's
wire format, so both must agree. When credentials exist, the same checks can be pointed at
the real API (ALGOT_KITE_CONTRACT_LIVE=1, not run in CI).
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from algot.broker.fixtures import FixtureMarketData
from algot.broker.kite import KiteDataClient
from algot.broker.marketdata import MarketDataSource

pytestmark = pytest.mark.req("FR-04")

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "kite"
START = datetime(2026, 12, 4, 3, 45, tzinfo=UTC)
END = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)


def _kite_from_fixtures() -> KiteDataClient:
    def handle(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/instruments/NSE":
            return httpx.Response(200, content=(FIXTURES / "instruments_NSE.csv").read_bytes())
        token = req.url.path.split("/")[3]
        body = json.loads((FIXTURES / "historical" / f"{token}.json").read_bytes())
        lo = datetime.strptime(req.url.params["from"] + "+0530", "%Y-%m-%d %H:%M:%S%z")
        hi = datetime.strptime(req.url.params["to"] + "+0530", "%Y-%m-%d %H:%M:%S%z")
        body["data"]["candles"] = [
            c
            for c in body["data"]["candles"]
            if lo <= datetime.strptime(c[0], "%Y-%m-%dT%H:%M:%S%z") <= hi
        ]
        return httpx.Response(200, json=body)

    return KiteDataClient("k", "t", transport=httpx.MockTransport(handle), sleep=lambda s: None)


@pytest.fixture(params=["fixtures", "kite_wire"])
def source(request: pytest.FixtureRequest) -> Iterator[MarketDataSource]:
    if request.param == "fixtures":
        yield FixtureMarketData(FIXTURES)
    else:
        client = _kite_from_fixtures()
        yield client
        client.close()


def test_instruments_contract(source: MarketDataSource) -> None:
    recs = source.fetch_instruments("NSE")
    assert recs
    assert all(r.exchange == "NSE" and r.tick_size >= 0 for r in recs)
    assert len({r.instrument_token for r in recs}) == len(recs)


def test_minute_candles_contract(source: MarketDataSource) -> None:
    resp = source.fetch_minute_candles(738561, START, END)
    ts = [c.ts for c in resp.candles]
    assert ts
    assert ts == sorted(ts)
    assert all(t.tzinfo is not None and START <= t <= END for t in ts)
    assert all(t.second == 0 for t in ts)
    assert len(resp.raw_sha256) == 64
    assert resp.instrument_token == 738561


def test_unknown_instrument_has_no_candles(source: MarketDataSource) -> None:
    if isinstance(source, KiteDataClient):
        pytest.skip("the wire fake only serves fixture tokens")
    assert list(source.fetch_minute_candles(1, START, END).candles) == []


@pytest.mark.skipif(os.environ.get("ALGOT_KITE_CONTRACT_LIVE") != "1", reason="live Kite only")
def test_live_kite_contract() -> None:  # pragma: no cover - needs credentials
    client = KiteDataClient(os.environ["ALGOT_KITE_API_KEY"], os.environ["ALGOT_KITE_ACCESS_TOKEN"])
    test_instruments_contract(client)
    day = datetime.now(UTC) - timedelta(days=7)
    resp = client.fetch_minute_candles(738561, day, day + timedelta(days=3))
    assert all(c.ts.tzinfo is not None for c in resp.candles)
