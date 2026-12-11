"""Pessimistic fill model (M0 spec section 8.2, architecture v2.1 SimBroker).

Pure functions on one bar. The reference price for a fill is a bar's open, treated as the mid.
Orders act no earlier than the bar after the signal bar (2 s close delay + 1 s latency), never
at a price inside the signal bar.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from algot.domain.types import Bar, Side
from algot.risk.costs import Bucket, CostModel

VOLUME_CAP = 0.10  # fill at most 10% of a bar's volume


def volume_cap(bar: Bar) -> int:
    return math.floor(bar.volume * VOLUME_CAP)


def locked(bar: Bar, band_low: float, band_high: float, tick: float) -> bool:
    """A bar that traded at one price on a price band: no fills (spec 8.2)."""
    if bar.high != bar.low:
        return False
    return bar.close >= band_high - tick / 2 or bar.close <= band_low + tick / 2


@dataclass(frozen=True, slots=True)
class Fill:
    qty: int
    price: float


def entry_fill(
    *,
    side: Side,
    limit: float,
    remaining: int,
    bar: Bar,
    bars_since_signal: int,
    bucket: Bucket,
    tick: float,
    model: CostModel,
    cap: int,
) -> Fill | None:
    """Marketable limit entry on the bar ``bars_since_signal`` after the signal bar (1 or 2).

    Fills at open plus half-spread and slippage if that is inside the limit; otherwise, on a
    later bar only, at the limit if the bar trades through it by at least one tick.
    """
    qty = min(remaining, cap)
    if qty <= 0:
        return None
    cost = model.marketable_cost(bucket, bar.open, tick)
    if side is Side.LONG:
        p = bar.open + cost
        if p <= limit + 1e-9:
            return Fill(qty, p)
        if bars_since_signal >= 2 and bar.low <= limit - tick + 1e-9:
            return Fill(qty, limit)
    else:
        p = bar.open - cost
        if p >= limit - 1e-9:
            return Fill(qty, p)
        if bars_since_signal >= 2 and bar.high >= limit + tick - 1e-9:
            return Fill(qty, limit)
    return None


@dataclass(frozen=True, slots=True)
class StopResult:
    triggered: bool
    fill: Fill | None
    gapped: bool  # triggered, but the bar never traded at the stop's limit


def stop_fill(
    *,
    side: Side,
    trigger: float,
    limit: float,
    already_triggered: bool,
    qty: int,
    bar: Bar,
    bucket: Bucket,
    tick: float,
    model: CostModel,
    cap: int,
) -> StopResult:
    """Protective stop-limit on one bar. Long positions have sell stops, shorts buy stops."""
    long = side is Side.LONG
    hit = already_triggered or (bar.low <= trigger if long else bar.high >= trigger)
    if not hit:
        return StopResult(False, None, False)
    n = min(qty, cap)
    base = (
        bar.open
        if already_triggered
        else (min(trigger, bar.open) if long else max(trigger, bar.open))
    )
    cost = model.stop_cost(bucket, base, tick, short=not long)
    if long:
        price = base - cost
        reachable = bar.high >= limit
        if price < limit:
            if not reachable:
                return StopResult(True, None, True)
            price = limit
    else:
        price = base + cost
        reachable = bar.low <= limit
        if price > limit:
            if not reachable:
                return StopResult(True, None, True)
            price = limit
    if n <= 0:
        return StopResult(True, None, False)
    return StopResult(True, Fill(n, price), False)


def marketable_exit_fill(
    *,
    side: Side,
    qty: int,
    bar: Bar,
    bucket: Bucket,
    tick: float,
    model: CostModel,
    cap: int,
    stop_costs: bool,
) -> Fill | None:
    """Exit priced from the bar's open (target, time, flatten, or a converted stop).

    The exit ladder (addendum P0-01) reaches its widest step within 20 s, so inside one minute
    it is modelled as a fill at the open less costs; a converted stop pays stop slippage.
    """
    n = min(qty, cap)
    if n <= 0:
        return None
    long = side is Side.LONG
    if stop_costs:
        cost = model.stop_cost(bucket, bar.open, tick, short=not long)
    else:
        cost = model.marketable_cost(bucket, bar.open, tick)
    return Fill(n, bar.open - cost if long else bar.open + cost)


__all__ = [
    "VOLUME_CAP",
    "Fill",
    "StopResult",
    "entry_fill",
    "locked",
    "marketable_exit_fill",
    "stop_fill",
    "volume_cap",
]
