"""FIXED price bands are order limits; dynamic ("No Band") stocks have none (oms.md D3)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from algot.backtest.universe import Bucket, Member
from algot.broker.orders import OrderRequest
from algot.broker.paper import PaperBroker
from algot.domain.ticks import inward_band
from algot.domain.types import Side
from algot.engine.bands import band_limit, exchange_band_limits
from algot.engine.session import TradingSession
from algot.oms.exit_pricing import ExitQuote
from algot.settings import ExitPricingConfig
from algot.strategy.base import InstrumentDay

TOKEN = 7


def _member(low: float, high: float, *, fixed: bool, prev_close: float = 99.97) -> Member:
    ctx = InstrumentDay(
        token=TOKEN,
        symbol="X",
        tick_paise=5,
        prev_close=prev_close,
        atr=2.0,
        rvol_baseline=None,
        band_low=low,
        band_high=high,
        short_eligible=True,
        band_fixed=fixed,
    )
    return Member(ctx, Bucket.A, 5e8, {})


@dataclass
class _Pos:
    member: Member
    proposal: Any
    exit_step: int
    exit_reason: str | None = "flatten"
    exit_started_at: datetime | None = None
    position_id: str = "p"


NOW = datetime(2026, 12, 14, 4, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _no_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("algot.engine.session.audit", lambda *a, **k: None)


def _exit_price(member: Member, side: Side, step: int, ltp: str = "100") -> Decimal:
    cfg = SimpleNamespace(
        exit_pricing=ExitPricingConfig(
            ladder_offsets_pct=(Decimal("0.1"), Decimal("0.3"), Decimal("0.6")),
            step_seconds=5,
            escalate_seconds=30,
            depth_max_age_seconds=2,
            ltp_max_age_seconds=5,
        ),
    )
    fake = SimpleNamespace(
        cfg=cfg,
        db=None,
        run_mode="paper",
        now=lambda: NOW,
        quotes={TOKEN: ExitQuote(ltp=Decimal(ltp), ltp_at=NOW)},
        _band_estimate=TradingSession._band_estimate,
    )
    pos = _Pos(member, SimpleNamespace(side=side, token=TOKEN), step)
    priced = TradingSession._exit_price(fake, pos)  # type: ignore[arg-type]
    assert priced is not None
    return priced.price


async def _broker_accepts(member: Member, side: Side, price: Decimal) -> None:
    broker = PaperBroker(
        tick_sizes={TOKEN: Decimal("0.05")},
        now=lambda: datetime(2026, 12, 14, tzinfo=UTC),
        bands=exchange_band_limits({TOKEN: member}),
    )
    await broker.place(
        OrderRequest(
            tag="SAAAA",
            exchange="NSE",
            tradingsymbol="X",
            instrument_token=TOKEN,
            transaction_type="SELL" if side is Side.LONG else "BUY",
            order_type="LIMIT",
            qty=1,
            limit_price=price,
        )
    )


def test_inward_band_rounds_in_to_the_tick() -> None:
    assert inward_band(89.973, 109.967, 5) == (pytest.approx(90.0), pytest.approx(109.95))
    assert inward_band(90.0, 110.0, 5) == (90.0, 110.0)


def test_only_fixed_bands_are_limits() -> None:
    assert band_limit(_member(89.973, 109.967, fixed=False)) is None
    assert band_limit(_member(89.973, 109.967, fixed=True)) == (Decimal("90.0"), Decimal("109.95"))
    assert exchange_band_limits({TOKEN: _member(80, 120, fixed=False)}) == {}


@pytest.mark.parametrize(("side", "expected"), [(Side.LONG, "90.00"), (Side.SHORT, "109.95")])
async def test_final_ladder_exit_is_inside_an_off_tick_fixed_band(
    side: Side, expected: str
) -> None:
    m = _member(89.973, 109.967, fixed=True)
    price = _exit_price(m, side, step=3)  # past the 3-step ladder: the band itself
    assert price == Decimal(expected)
    await _broker_accepts(m, side, price)  # the exchange does not reject the last step


async def test_ladder_steps_never_leave_a_fixed_band() -> None:
    m = _member(89.973, 109.967, fixed=True)
    price = _exit_price(m, Side.LONG, step=2, ltp="90.2")  # 0.6% below 90.2 is under the band
    assert price == Decimal("90.00")
    await _broker_accepts(m, Side.LONG, price)


async def test_dynamic_band_beyond_ten_percent_still_exits() -> None:
    m = _member(89.973, 109.967, fixed=False)
    price = _exit_price(m, Side.LONG, step=0, ltp="85")  # 15% below the estimate: allowed
    assert price < Decimal("89.973")
    await _broker_accepts(m, Side.LONG, price)  # no band is enforced for a dynamic stock
