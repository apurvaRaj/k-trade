"""Paper broker fills (ADR-0021) and the modification cap (ADR-0022)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from algot.broker.marketdata import FeedTick, FeedTicks
from algot.broker.orders import BrokerRejected, ModifyRequest, OrderRequest
from algot.broker.paper import BROKER_MAX_MODIFICATIONS, PaperBroker

TS = datetime(2026, 12, 14, 4, 0, tzinfo=UTC)
TOKEN = 738561


def _broker(**kw: object) -> PaperBroker:
    return PaperBroker(tick_sizes={TOKEN: Decimal("0.05")}, now=lambda: TS, **kw)  # type: ignore[arg-type]


def _tick(price: str, volume: int, bid: str | None = None, ask: str | None = None) -> FeedTicks:
    return FeedTicks(
        received_at=TS,
        ticks=[
            FeedTick(
                instrument_token=TOKEN,
                last_price=Decimal(price),
                cumulative_volume=volume,
                exchange_ts=TS,
                last_trade_ts=TS,
                best_bid=None if bid is None else Decimal(bid),
                best_ask=None if ask is None else Decimal(ask),
            )
        ],
        raw=b"",
    )


def _req(
    tt: str = "BUY",
    ot: str = "LIMIT",
    qty: int = 10,
    limit: str = "100",
    trigger: str | None = None,
    tag: str = "SAAAA",
) -> OrderRequest:
    return OrderRequest(
        tag=tag,
        exchange="NSE",
        tradingsymbol="RELIANCE",
        instrument_token=TOKEN,
        transaction_type=tt,  # type: ignore[arg-type]
        order_type=ot,  # type: ignore[arg-type]
        qty=qty,
        limit_price=Decimal(limit),
        trigger_price=None if trigger is None else Decimal(trigger),
    )


@pytest.mark.req("FR-08")
async def test_marketable_buy_waits_a_tick_and_fills_against_volume() -> None:
    b = _broker()
    b.on_ticks(_tick("99.9", 1000))
    oid = await b.place(_req(qty=30))
    assert b.on_ticks(_tick("99.9", 1000)) == []  # placed after this tick's volume: nothing
    trades = b.on_ticks(_tick("99.9", 1200))  # 200 traded -> cap 20
    assert [(t.qty, t.price) for t in trades] == [(20, Decimal("99.95"))]
    trades = b.on_ticks(_tick("99.9", 1300, ask="99.95"))  # 100 traded -> 10 more
    assert [t.qty for t in trades] == [10]
    (o,) = await b.orders()
    assert o.broker_order_id == oid
    assert o.status == "COMPLETE"
    assert o.filled_qty == 30
    assert await b.net_positions() == {TOKEN: 30}
    assert len(await b.trades()) == 2


async def test_limit_not_reached_does_not_fill_and_sell_mirrors() -> None:
    b = _broker()
    b.on_ticks(_tick("100", 0))
    await b.place(_req(limit="99"))
    assert b.on_ticks(_tick("100", 1000)) == []
    await b.place(_req(tt="SELL", limit="101", tag="SBBBB"))
    assert b.on_ticks(_tick("100.5", 2000, bid="100.45")) == []
    trades = b.on_ticks(_tick("101.2", 3000, bid="101.10"))
    assert [(t.transaction_type, t.price) for t in trades] == [("SELL", Decimal("101.10"))]


async def test_volume_reset_gives_no_volume() -> None:
    b = _broker()
    b.on_ticks(_tick("100", 5000))
    await b.place(_req())
    assert b.on_ticks(_tick("100", 10)) == []


async def test_stop_triggers_then_works_as_limit() -> None:
    b = _broker()
    b.on_ticks(_tick("100", 0))
    oid = await b.place(_req(tt="SELL", ot="SL", limit="94.5", trigger="95"))
    assert b.on_ticks(_tick("96", 1000)) == []
    (o,) = await b.orders()
    assert o.status == "TRIGGER_PENDING"
    assert b.on_ticks(_tick("94", 2000)) == []  # gapped below the limit: triggered, unfilled
    (o,) = await b.orders()
    assert o.status == "OPEN"
    trades = b.on_ticks(_tick("94.8", 3000))
    assert trades[0].price == Decimal("94.75")
    assert trades[0].broker_order_id == oid
    # buy stop for a short
    b2 = _broker()
    b2.on_ticks(_tick("100", 0))
    await b2.place(_req(tt="BUY", ot="SL", limit="105.5", trigger="105"))
    assert b2.on_ticks(_tick("104", 1000)) == []
    assert b2.on_ticks(_tick("105", 2000))[0].price == Decimal("105.05")


@pytest.mark.req("A-ONE-EXIT-ORDER")
async def test_modify_stop_into_limit_and_cap() -> None:
    b = _broker()
    b.on_ticks(_tick("100", 0))
    oid = await b.place(_req(tt="SELL", ot="SL", limit="94.5", trigger="95"))
    await b.modify(oid, ModifyRequest(order_type="LIMIT", limit_price=Decimal("99")))
    (o,) = await b.orders()
    assert o.order_type == "LIMIT"
    assert o.status == "OPEN"
    assert o.modifications == 1
    assert b.on_ticks(_tick("99.5", 1000))[0].price == Decimal("99.45")
    oid2 = await b.place(_req(tt="SELL", ot="SL", limit="94.5", trigger="95", tag="SCCCC"))
    for _ in range(BROKER_MAX_MODIFICATIONS - 1):
        await b.modify(oid2, ModifyRequest("SL", Decimal("94.5"), Decimal("95")))
    await b.modify(oid2, ModifyRequest("SL", Decimal("94"), Decimal("95"), qty=20))
    with pytest.raises(BrokerRejected, match="modifications"):
        await b.modify(oid2, ModifyRequest("SL", Decimal("94.5"), Decimal("95")))


async def test_refusals() -> None:
    b = _broker()
    with pytest.raises(BrokerRejected, match="unknown instrument"):
        await b.place(OrderRequest("SX", "NSE", "X", 1, "BUY", "LIMIT", 1, Decimal(1)))
    oid = await b.place(_req())
    with pytest.raises(BrokerRejected, match="already used"):
        await b.place(_req())
    with pytest.raises(BrokerRejected, match="unknown order"):
        await b.cancel("nope")
    b.on_ticks(_tick("99", 0))
    b.on_ticks(_tick("99", 50))  # 5 filled
    with pytest.raises(BrokerRejected, match="exceed the filled"):
        await b.modify(oid, ModifyRequest("LIMIT", Decimal(100), qty=5))
    await b.cancel(oid)
    with pytest.raises(BrokerRejected, match="CANCELLED"):
        await b.cancel(oid)
    # zero slippage, no depth: fills at last price
    b0 = _broker(slippage_ticks=0)
    b0.on_ticks(_tick("100", 0))
    await b0.place(_req(tt="SELL", limit="99"))
    assert b0.on_ticks(_tick("100", 100))[0].price == Decimal("100")


# ---------------------------------------------------------------- D3 price bands, D4 margin

BAND = (Decimal("90"), Decimal("110"))


async def test_order_outside_band_is_rejected() -> None:
    b = _broker(bands={TOKEN: BAND})
    with pytest.raises(BrokerRejected, match="circuit"):
        await b.place(_req(limit="110.05"))
    with pytest.raises(BrokerRejected, match="circuit"):
        await b.place(_req("SELL", "SL", limit="89.95", trigger="95", tag="SBBBB"))
    await b.place(_req(limit="110"))  # on the limit is allowed


async def test_no_fill_while_locked_at_band_limit() -> None:
    b = _broker(bands={TOKEN: BAND})
    await b.place(_req(limit="110"))
    b.on_ticks(_tick("110", 1000))
    assert b.on_ticks(_tick("110", 2000, ask="110")) == []
    assert len(b.on_ticks(_tick("109.5", 3000, ask="109.5"))) == 1


async def test_margin_rejects_entry_beyond_capital() -> None:
    b = _broker(margin_capital=Decimal("1000"))
    with pytest.raises(BrokerRejected, match="Insufficient funds"):
        await b.place(_req(qty=11, limit="100"))
    await b.place(_req(qty=10, limit="100"))  # exactly 1x
    with pytest.raises(BrokerRejected, match="Insufficient funds"):
        await b.place(_req("SELL", qty=1, limit="100", tag="SBBBB"))  # second entry, short side


async def test_exit_needs_no_margin() -> None:
    b = _broker(margin_capital=Decimal("1000"), volume_cap_pct=Decimal("100"))
    await b.place(_req(qty=10, limit="100"))
    b.on_ticks(_tick("99", 0, ask="99"))
    assert b.on_ticks(_tick("99", 1000, ask="99"))
    await b.place(_req("SELL", "SL", qty=10, limit="90", trigger="95", tag="SBBBB"))
    await b.place(_req("SELL", qty=10, limit="101", tag="SCCCC"))
