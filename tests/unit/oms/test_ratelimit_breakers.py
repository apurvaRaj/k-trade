"""Rate limiter (NFR-06, NFR-11) and breaker rules (FR-13), without a database."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from algot.broker.orders import OrderRequest
from algot.broker.paper import PaperBroker
from algot.broker.ratelimit import RateLimitedBroker, SlidingWindowLimiter
from algot.risk.breakers import BreakerInputs, BreakerLimits, next_active, tripped
from algot.settings import ConfigError, load_settings

CONFIG_DIR = Path(__file__).resolve().parents[3] / "config"


class FakeTime:
    """Monotonic time that moves only when the limiter sleeps."""

    def __init__(self) -> None:
        self.t = 0.0
        self.calls: list[float] = []

    def monotonic(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.t += seconds
        await asyncio.sleep(0)


def _max_in_window(times: list[float], window: float) -> int:
    best = 0
    for i, start in enumerate(times):
        best = max(best, sum(1 for t in times[i:] if t < start + window))
    return best


@pytest.mark.req("NFR-06", "NFR-11")
async def test_order_burst_stays_under_kite_limits() -> None:
    ft = FakeTime()
    paper = PaperBroker(
        tick_sizes={1: Decimal("0.05")}, now=lambda: datetime(2026, 12, 14, tzinfo=UTC)
    )
    broker = RateLimitedBroker(
        paper,
        orders_per_second=8,
        orders_per_minute=180,
        reads_per_second=8,
        monotonic=ft.monotonic,
        sleep=ft.sleep,
    )
    stamps: list[float] = []
    for i in range(400):  # a burst far above both limits: every call waits, none fails
        await broker.place(
            OrderRequest(
                tag=f"SBURST{i:06d}",
                exchange="NSE",
                tradingsymbol="X",
                instrument_token=1,
                transaction_type="BUY",
                order_type="LIMIT",
                qty=1,
                limit_price=Decimal("10"),
            )
        )
        stamps.append(ft.t)
    assert len(await paper.orders()) == 400
    assert _max_in_window(stamps, 1.0) <= 8  # under Kite's 10 a second (NFR-11)
    assert _max_in_window(stamps, 60.0) <= 180  # under Kite's 200 a minute
    assert stamps[-1] >= 60  # the burst was spread out, not dropped
    reads_before = ft.t
    for _ in range(8):
        await broker.orders()  # reads have their own window
    assert ft.t - reads_before < 1.0


async def test_concurrent_callers_share_one_window() -> None:
    ft = FakeTime()
    lim = SlidingWindowLimiter(3, 1.0, monotonic=ft.monotonic, sleep=ft.sleep)
    stamps: list[float] = []

    async def call() -> None:
        await lim.acquire()
        stamps.append(ft.t)

    await asyncio.gather(*(call() for _ in range(10)))
    assert _max_in_window(sorted(stamps), 1.0) <= 3
    assert lim.waited > 0
    with pytest.raises(ValueError, match="at least 1"):
        SlidingWindowLimiter(0, 1.0)


@pytest.mark.req("NFR-11")
def test_order_rate_above_the_hard_ceiling_is_refused(tmp_path: Path) -> None:
    for name in ("base.yaml", "backtest.yaml", "live.yaml"):
        (tmp_path / name).write_text((CONFIG_DIR / name).read_text())
    (tmp_path / "paper.yaml").write_text("rate_limits:\n  orders_per_second: 10\n")
    with pytest.raises(ConfigError, match="hard ceiling"):
        load_settings("paper", tmp_path, environ={})


LIMITS = BreakerLimits(
    daily_loss_cap=Decimal(1500),
    max_consecutive_losses=3,
    max_orders_per_day=40,
    data_stale_seconds=30,
    unknown_order_seconds=60,
)
CALM = BreakerInputs(
    day_pnl=Decimal(0),
    consecutive_losses=0,
    orders_today=0,
    seconds_since_tick=1.0,
    market_open=True,
    oldest_unknown_seconds=None,
    mismatch=False,
    foreign_positions=False,
)


@pytest.mark.req("FR-13")
@pytest.mark.parametrize(
    ("change", "breaker"),
    [
        ({"day_pnl": Decimal(-1500)}, "daily_loss"),
        ({"consecutive_losses": 3}, "consecutive_losses"),
        ({"orders_today": 40}, "max_orders"),
        ({"seconds_since_tick": 31.0}, "stale_data"),
        ({"seconds_since_tick": None}, "stale_data"),
        ({"oldest_unknown_seconds": 60.0}, "unknown_order"),
        ({"mismatch": True}, "mismatch"),
        ({"foreign_positions": True}, "foreign_positions"),
    ],
)
def test_each_breaker_trips_on_its_input(change: dict[str, object], breaker: str) -> None:
    from dataclasses import replace

    assert tripped(CALM, LIMITS) == {}
    got = tripped(replace(CALM, **change), LIMITS)  # type: ignore[arg-type]
    assert set(got) == {breaker}
    assert got[breaker]


def test_stale_data_only_counts_while_the_market_is_open() -> None:
    from dataclasses import replace

    assert tripped(replace(CALM, seconds_since_tick=None, market_open=False), LIMITS) == {}


@pytest.mark.req("FR-13")
def test_latching_operator_and_following_breakers() -> None:
    active, trips, cleared = next_active(
        {},
        {"daily_loss": "a", "stale_data": "b", "mismatch": "c"},
        operator_cleared=frozenset(),
    )
    assert set(trips) == set(active) == {"daily_loss", "stale_data", "mismatch"}
    # conditions gone: stale data follows its input, daily loss latches, mismatch waits
    active, trips, cleared = next_active(active, {}, operator_cleared=frozenset())
    assert set(active) == {"daily_loss", "mismatch"}
    assert cleared == ["stale_data"]
    assert trips == {}
    # the operator's resume clears a mismatch only once the condition is gone
    still, _, _ = next_active(active, {"mismatch": "c"}, operator_cleared=frozenset({"mismatch"}))
    assert "mismatch" in still
    active, _, cleared = next_active(active, {}, operator_cleared=frozenset({"mismatch"}))
    assert set(active) == {"daily_loss"}
    assert cleared == ["mismatch"]
