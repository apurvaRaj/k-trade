"""Exchange price-band limits handed to the order side (paper broker and OMS).

Only FIXED bands are hard limits. Most F&O stocks are "No Band" (dynamic range): the
universe's +-10% for them is an estimate for strategies, not an exchange limit, so it must
never reject an order or lock a fill (that could trap a position). Limits are rounded inward
to the tick (``domain.ticks.inward_band``).
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal

from algot.backtest.universe import Member
from algot.domain.ticks import inward_band


def band_limit(member: Member) -> tuple[Decimal, Decimal] | None:
    ctx = member.ctx
    if not ctx.band_fixed:
        return None
    low, high = inward_band(ctx.band_low, ctx.band_high, ctx.tick_paise)
    return Decimal(str(round(low, 2))), Decimal(str(round(high, 2)))


def exchange_band_limits(members: Mapping[int, Member]) -> dict[int, tuple[Decimal, Decimal]]:
    out: dict[int, tuple[Decimal, Decimal]] = {}
    for token, m in members.items():
        limit = band_limit(m)
        if limit is not None:
            out[token] = limit
    return out


__all__ = ["band_limit", "exchange_band_limits"]
