"""A-EXIT-PRICING: side-aware ladder, band clamp, gap exit, stale depth and last price."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from algot.oms.exit_pricing import ExitQuote, exit_price
from algot.settings import ExitPricingConfig

NOW = datetime(2026, 12, 14, 9, 45, tzinfo=UTC)
CFG = ExitPricingConfig(
    ladder_offsets_pct=(Decimal("0.25"), Decimal("0.5"), Decimal("1"), Decimal("2")),
    step_seconds=5,
    escalate_seconds=30,
    depth_max_age_seconds=2,
    ltp_max_age_seconds=5,
)
TICK = Decimal("0.05")
BAND = (Decimal("900"), Decimal("1100"))


def price(
    long: bool, step: int, quote: ExitQuote, *, started: datetime = NOW, band=BAND, hard=True
):  # type: ignore[no-untyped-def]
    return exit_price(
        long=long,
        step=step,
        quote=quote,
        now=NOW,
        exit_started_at=started,
        band=band if hard else None,
        estimate=band,
        tick=TICK,
        cfg=CFG,
    )


def ltp_only(ltp: str, age: int = 0) -> ExitQuote:
    return ExitQuote(ltp=Decimal(ltp), ltp_at=NOW - timedelta(seconds=age))


@pytest.mark.req("A-EXIT-PRICING")
def test_ladder_is_side_aware_and_steps_out() -> None:
    q = ltp_only("1000")
    sells = [price(True, n, q) for n in range(5)]
    buys = [price(False, n, q) for n in range(5)]
    assert [p.price for p in sells if p] == [
        Decimal("997.50"),
        Decimal("995.00"),
        Decimal("990.00"),
        Decimal("980.00"),
        Decimal("900"),  # past the ladder: the band
    ]
    assert [p.price for p in buys if p] == [
        Decimal("1002.50"),
        Decimal("1005.00"),
        Decimal("1010.00"),
        Decimal("1020.00"),
        Decimal("1100"),
    ]
    assert [p.basis for p in sells] == ["ltp"] * 4 + ["band"]


@pytest.mark.req("A-EXIT-PRICING")
def test_exit_never_goes_beyond_the_circuit_band() -> None:
    # last price at the lower circuit: a 2% step would be 1.96% below the band
    p = price(True, 3, ltp_only("902"))
    assert p is not None
    assert p.price == Decimal("900")
    assert p.clamped
    b = price(False, 3, ltp_only("1098"))
    assert b is not None
    assert b.price == Decimal("1100")


@pytest.mark.req("A-EXIT-PRICING")
def test_gap_exit_is_priced_from_the_market_not_the_stop() -> None:
    # the stop was 1000 and the stock gapped to 940: the ladder starts from 940
    p = price(True, 0, ltp_only("940"))
    assert p is not None
    assert p.price == Decimal("937.65")
    assert p.reference == Decimal("940")
    assert p.price >= BAND[0]


@pytest.mark.req("A-EXIT-PRICING")
def test_fresh_depth_wins_and_stale_depth_falls_back_to_ltp() -> None:
    fresh = ExitQuote(
        ltp=Decimal("1000"),
        ltp_at=NOW,
        bid=Decimal("999"),
        ask=Decimal("1001"),
        depth_at=NOW - timedelta(seconds=2),
    )
    p = price(True, 0, fresh)
    assert p is not None
    assert p.basis == "depth"
    assert p.reference == Decimal("999")
    q = price(False, 0, fresh)
    assert q is not None
    assert q.basis == "depth"
    assert q.reference == Decimal("1001")
    stale = ExitQuote(
        ltp=Decimal("1000"),
        ltp_at=NOW,
        bid=Decimal("999"),
        ask=Decimal("1001"),
        depth_at=NOW - timedelta(seconds=3),
    )
    p = price(True, 0, stale)
    assert p is not None
    assert p.basis == "ltp"
    assert p.reference == Decimal("1000")


@pytest.mark.req("A-EXIT-PRICING")
def test_stale_depth_and_ltp_wait_then_escalate_to_the_band() -> None:
    stale = ExitQuote(ltp=Decimal("1000"), ltp_at=NOW - timedelta(seconds=6))
    assert price(True, 0, stale, started=NOW - timedelta(seconds=10)) is None
    p = price(True, 0, stale, started=NOW - timedelta(seconds=30))
    assert p is not None
    assert (p.price, p.basis) == (Decimal("900"), "band_stale")
    b = price(False, 0, ExitQuote(), started=NOW - timedelta(seconds=31))
    assert b is not None
    assert b.price == Decimal("1100")


@pytest.mark.req("A-EXIT-PRICING")
def test_dynamic_band_is_an_estimate_that_never_clamps_or_rejects() -> None:
    # No Band stock: the universe's 900-1100 is an estimate. A 2% step from 902 goes below it.
    p = price(True, 3, ltp_only("902"), hard=False)
    assert p is not None
    assert p.price == Decimal("883.95")
    assert not p.clamped
    # the last step and the stale escalation still need a tick-aligned price: the estimate
    last = price(True, 4, ExitQuote(), hard=False)
    assert last is not None
    assert last.price == Decimal("900")
    stale = price(False, 0, ExitQuote(), started=NOW - timedelta(seconds=31), hard=False)
    assert stale is not None
    assert stale.price == Decimal("1100")
