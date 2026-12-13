"""Tick arithmetic in integer paise so order prices are exact multiples of the tick."""

from __future__ import annotations

import math


def to_paise(price: float) -> int:
    return round(price * 100)


def round_to_tick(price: float, tick_paise: int, *, up: bool) -> float:
    """Round ``price`` to a multiple of the tick, up or down. Tolerates float noise."""
    if tick_paise <= 0:
        raise ValueError("tick must be positive")
    raw = price * 100 / tick_paise
    near = round(raw)
    steps = near if abs(raw - near) < 1e-6 else (math.ceil(raw) if up else math.floor(raw))
    return steps * tick_paise / 100


def inward_band(low: float, high: float, tick_paise: int) -> tuple[float, float]:
    """The price band as orders may use it: low rounded up and high rounded down to the tick.

    NSE band levels are not tick multiples (previous close 99.97 x 0.9 = 89.973), so the
    nearest valid price inside the band is the rounded-in limit. One place for the paper
    broker, the OMS and the exit ladder, so an order is never priced just outside the band.
    """
    return round_to_tick(low, tick_paise, up=True), round_to_tick(high, tick_paise, up=False)


def tick_rupees(tick_paise: int) -> float:
    return tick_paise / 100


__all__ = ["inward_band", "round_to_tick", "tick_rupees", "to_paise"]
