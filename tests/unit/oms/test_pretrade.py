"""Runtime pre-trade risk (pure)."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest

from algot.risk.pretrade import (
    EngineFlags,
    Exposure,
    RuntimeLimits,
    pretrade_check,
    venture_loss,
    venture_stop_breached,
)
from algot.settings import Settings

EMPTY = Exposure(
    open_positions=0,
    gross_notional=Decimal(0),
    orders_today=0,
    unknown_orders=0,
    realised_today=Decimal(0),
)


def _limits(settings: Settings) -> RuntimeLimits:
    return RuntimeLimits.from_config(settings.config)


def test_limits_from_config(settings: Settings) -> None:
    lim = _limits(settings)
    assert lim.position_notional_cap == Decimal(33333)
    assert lim.max_open_positions == 3


@pytest.mark.req("FR-06", "FR-07")
def test_approves_within_limits(settings: Settings) -> None:
    d = pretrade_check(
        qty=10,
        limit_price=Decimal("1000"),
        limits=_limits(settings),
        exposure=EMPTY,
        flags=EngineFlags(),
    )
    assert d.approved
    assert d.qty == 10
    assert d.reason is None
    assert d.checks["notional"] == "10000"


@pytest.mark.req("FR-06", "A-UNKNOWN-LIVE", "NFR-02")
@pytest.mark.parametrize(
    ("exposure", "flags", "reason"),
    [
        (EMPTY, EngineFlags(venture_latched=True), "venture_stop"),
        (replace(EMPTY, unknown_orders=1), EngineFlags(), "unknown_order"),
        (EMPTY, EngineFlags(incident_open=True), "incident_open"),
        (EMPTY, EngineFlags(unreconciled=True), "unreconciled"),
        (EMPTY, EngineFlags(foreign_positions=True), "foreign_positions"),
        (EMPTY, EngineFlags(data_stale=True), "data_stale"),
        (EMPTY, EngineFlags(breakers=frozenset({"x"})), "breaker"),
        (replace(EMPTY, realised_today=Decimal(-1500)), EngineFlags(), "daily_loss_cap"),
        (
            replace(EMPTY, realised_today=Decimal(-1000), unrealised=Decimal(-600)),
            EngineFlags(),
            "daily_loss_cap",
        ),
        (replace(EMPTY, consecutive_losses=3), EngineFlags(), "consecutive_losses"),
        (replace(EMPTY, open_positions=3), EngineFlags(), "max_positions"),
        (replace(EMPTY, orders_today=40), EngineFlags(), "max_orders"),
        # a working entry counts toward gross exposure
        (replace(EMPTY, gross_notional=Decimal(95_000)), EngineFlags(), "gross_exposure"),
    ],
)
def test_rejections(
    settings: Settings, exposure: Exposure, flags: EngineFlags, reason: str
) -> None:
    d = pretrade_check(
        qty=10,
        limit_price=Decimal("1000"),
        limits=_limits(settings),
        exposure=exposure,
        flags=flags,
    )
    assert not d.approved
    assert d.qty == 0
    assert d.reason == reason
    assert d.checks["failed"] == reason


def test_notional_and_qty_rejections(settings: Settings) -> None:
    lim = _limits(settings)
    assert (
        pretrade_check(
            qty=0, limit_price=Decimal(1), limits=lim, exposure=EMPTY, flags=EngineFlags()
        ).reason
        == "qty_zero"
    )
    # the per-position cap is sizing's (at the reference price), not pre-trade's
    assert pretrade_check(
        qty=40, limit_price=Decimal(1000), limits=lim, exposure=EMPTY, flags=EngineFlags()
    ).approved


@pytest.mark.req("A-HARD-CEILINGS")
def test_hard_ceilings_hold_at_runtime(settings: Settings) -> None:
    raised = replace(
        _limits(settings),
        max_open_positions=50,
        max_order_notional=Decimal(10_000_000),
        position_notional_cap=Decimal(10_000_000),
        leverage=Decimal(5),
        venture_stop=Decimal(1_000_000),
    )
    big = pretrade_check(
        qty=200, limit_price=Decimal(1000), limits=raised, exposure=EMPTY, flags=EngineFlags()
    )
    assert big.reason == "order_notional"
    five = pretrade_check(
        qty=1,
        limit_price=Decimal(10),
        limits=raised,
        exposure=replace(EMPTY, open_positions=5),
        flags=EngineFlags(),
    )
    assert five.reason == "max_positions"
    gross = pretrade_check(
        qty=10,
        limit_price=Decimal(1000),
        limits=raised,
        exposure=replace(EMPTY, gross_notional=Decimal(95_000)),
        flags=EngineFlags(),
    )
    assert gross.reason == "gross_exposure"  # leverage clamped to 1x
    assert venture_stop_breached(Decimal(25_000), raised)


@pytest.mark.req("FR-17")
def test_venture_loss_counts_running_costs(settings: Settings) -> None:
    lim = _limits(settings)
    loss = venture_loss(net_pnl_total=Decimal(-20_000), running_costs=Decimal(5_000))
    assert loss == Decimal(25_000)
    assert venture_stop_breached(loss, lim)
    assert not venture_stop_breached(
        venture_loss(net_pnl_total=Decimal(1_000), running_costs=Decimal(5_000)), lim
    )
