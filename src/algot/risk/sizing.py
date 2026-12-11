"""Position sizing and stop filters (M0 spec sections 4.5 and 7)."""

from __future__ import annotations

import math
from dataclasses import dataclass

from algot.risk.costs import Bucket, CostModel, round_trip_estimate_pct

COST_FLOOR_MULT = 3.0  # R >= 3 x round-trip cost estimate
WIDTH_CAP_ATR = 0.6  # R <= 0.6 x ATR14d


@dataclass(frozen=True, slots=True)
class SizingLimits:
    risk_per_trade: float = 500.0  # rupees, includes estimated round-trip costs
    notional_cap: float = 33_000.0  # capital / max positions


@dataclass(frozen=True, slots=True)
class Sizing:
    qty: int
    reason: str | None  # None = approved
    rt_cost_pct: float
    risk_per_share: float

    @property
    def approved(self) -> bool:
        return self.reason is None and self.qty > 0


def size_entry(
    *,
    ref_price: float,
    stop: float,
    atr: float,
    bucket: Bucket,
    tick: float,
    limits: SizingLimits,
    model: CostModel | None = None,
) -> Sizing:
    """qty = floor(min(risk / (R + cost per share), cap / ref)); skip on the stop filters."""
    r = abs(ref_price - stop)
    rt = round_trip_estimate_pct(bucket, ref_price, tick, limits.notional_cap, model)
    if r <= 0:
        return Sizing(0, "zero_risk", rt, r)
    if r < COST_FLOOR_MULT * rt * ref_price:
        return Sizing(0, "cost_floor", rt, r)
    if r > WIDTH_CAP_ATR * atr:
        return Sizing(0, "width_cap", rt, r)
    cost_per_share = rt * ref_price
    qty = math.floor(
        min(limits.risk_per_trade / (r + cost_per_share), limits.notional_cap / ref_price)
    )
    if qty <= 0:
        return Sizing(0, "qty_zero", rt, r)
    return Sizing(qty, None, rt, r)


__all__ = ["COST_FLOOR_MULT", "WIDTH_CAP_ATR", "Sizing", "SizingLimits", "size_entry"]
