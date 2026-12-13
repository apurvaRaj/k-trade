"""Automatic breakers (FR-13): which ones are tripped, from measured inputs. Pure.

A tripped breaker blocks new entries; open positions keep their stops and exits (spec
section 7). The session records every trip and every clear as an event with an alert.

| Breaker | Trips when | Clears |
|---|---|---|
| ``daily_loss`` | realised + open mark-to-market <= -daily loss cap (Rs 1,500) | next session |
| ``consecutive_losses`` | 3 losing trades in a row today | next session |
| ``max_orders`` | 40 order rows today | next session |
| ``stale_data`` | no tick for ``data_stale_seconds`` while the market is open | fresh ticks |
| ``unknown_order`` | an order UNKNOWN for ``unknown_order_breaker_seconds`` | no UNKNOWN orders |
| ``mismatch`` | a reconciliation found a mismatch | operator ``resume`` |
| ``foreign_positions`` | positions or orders AlgoT did not place | clean reconciliation |
| ``queue_overflow`` | the event queue was full and a feed event was dropped | next session |

Day-scoped breakers latch for the session; the others follow their input.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

LATCHING = frozenset({"daily_loss", "consecutive_losses", "max_orders", "queue_overflow"})
OPERATOR_CLEARED = frozenset({"mismatch"})
ALL_BREAKERS = (
    "daily_loss",
    "consecutive_losses",
    "max_orders",
    "stale_data",
    "unknown_order",
    "mismatch",
    "foreign_positions",
    "queue_overflow",
)


@dataclass(frozen=True, slots=True)
class BreakerInputs:
    day_pnl: Decimal  # realised net of charges plus open mark-to-market
    consecutive_losses: int
    orders_today: int
    seconds_since_tick: float | None  # None: no tick yet
    market_open: bool
    oldest_unknown_seconds: float | None  # None: no UNKNOWN order
    mismatch: bool
    foreign_positions: bool


@dataclass(frozen=True, slots=True)
class BreakerLimits:
    daily_loss_cap: Decimal
    max_consecutive_losses: int
    max_orders_per_day: int
    data_stale_seconds: float
    unknown_order_seconds: float


def tripped(i: BreakerInputs, lim: BreakerLimits) -> dict[str, str]:
    """Breakers whose condition holds now, each with a short reason."""
    out: dict[str, str] = {}
    if i.day_pnl <= -lim.daily_loss_cap:
        out["daily_loss"] = f"day P&L Rs {i.day_pnl} at or below -Rs {lim.daily_loss_cap}"
    if i.consecutive_losses >= lim.max_consecutive_losses:
        out["consecutive_losses"] = f"{i.consecutive_losses} losing trades in a row"
    if i.orders_today >= lim.max_orders_per_day:
        out["max_orders"] = f"{i.orders_today} orders today (limit {lim.max_orders_per_day})"
    if i.market_open and (
        i.seconds_since_tick is None or i.seconds_since_tick > lim.data_stale_seconds
    ):
        age = "no tick yet" if i.seconds_since_tick is None else f"{i.seconds_since_tick:.0f} s"
        out["stale_data"] = f"no market data for {age}"
    if (
        i.oldest_unknown_seconds is not None
        and i.oldest_unknown_seconds >= lim.unknown_order_seconds
    ):
        out["unknown_order"] = f"an order has been UNKNOWN for {i.oldest_unknown_seconds:.0f} s"
    if i.mismatch:
        out["mismatch"] = "reconciliation mismatch"
    if i.foreign_positions:
        out["foreign_positions"] = "positions or orders AlgoT did not place"
    return out


def next_active(
    active: dict[str, str], now_tripped: dict[str, str], *, operator_cleared: frozenset[str]
) -> tuple[dict[str, str], dict[str, str], list[str]]:
    """New active set, the breakers newly tripped, and the ones cleared.

    Latching breakers stay until the session ends; ``mismatch`` stays until the operator
    clears it (``operator_cleared``); the rest clear when their condition no longer holds.
    """
    new = dict(active)
    trips = {k: v for k, v in now_tripped.items() if k not in active}
    new.update(trips)
    cleared: list[str] = []
    for name in list(new):
        if name in LATCHING or name in now_tripped:
            continue
        if name in OPERATOR_CLEARED and name not in operator_cleared:
            continue
        del new[name]
        cleared.append(name)
    return new, trips, cleared


__all__ = [
    "ALL_BREAKERS",
    "LATCHING",
    "OPERATOR_CLEARED",
    "BreakerInputs",
    "BreakerLimits",
    "next_active",
    "tripped",
]
