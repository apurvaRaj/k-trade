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


def tick_rupees(tick_paise: int) -> float:
    return tick_paise / 100


__all__ = ["round_to_tick", "tick_rupees", "to_paise"]
