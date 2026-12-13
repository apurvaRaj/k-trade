"""Exit price policy (addendum P0-01, P0-10; A-EXIT-PRICING). Pure: no I/O, no clock.

- Exits bypass the entry collar and never go beyond a FIXED circuit band. A DYNAMIC (No Band)
  stock has no hard limit: its estimated band (already rounded inward to the tick by the
  caller) only prices the last step and never clamps or rejects an earlier one.
- Side-aware: a long exit sells at or below the reference, a short exit buys at or above it.
- The reference is the best bid (sell) or ask (buy) while the depth is at most
  ``depth_max_age_seconds`` old, else the last price while it is at most
  ``ltp_max_age_seconds`` old. With neither fresh there is no price and the caller waits,
  until ``escalate_seconds`` after the exit began; then the band price is used.
- Step ``n`` is ``ladder_offsets_pct[n]`` through the reference; past the last step it is the
  band price. A gap (the reference already beyond the stop) needs no special case because the
  offsets are taken from where the market is now, not from the stop.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Literal

from algot.settings import ExitPricingConfig

Basis = Literal["depth", "ltp", "band", "band_stale"]


@dataclass(frozen=True, slots=True)
class ExitQuote:
    """What the feed last said about one instrument."""

    ltp: Decimal | None = None
    ltp_at: datetime | None = None
    bid: Decimal | None = None
    ask: Decimal | None = None
    depth_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ExitPrice:
    price: Decimal
    basis: Basis
    step: int
    reference: Decimal | None
    clamped: bool  # the ladder price was beyond the band and was pulled back to it


def _round(price: Decimal, tick: Decimal, *, up: bool) -> Decimal:
    steps = (price / tick).to_integral_value(rounding=ROUND_CEILING if up else ROUND_FLOOR)
    return steps * tick


def _age(now: datetime, at: datetime | None) -> float | None:
    return None if at is None else (now - at).total_seconds()


def reference_price(
    *, long: bool, quote: ExitQuote, now: datetime, cfg: ExitPricingConfig
) -> tuple[Decimal, Literal["depth", "ltp"]] | None:
    """The fresh price an exit steps away from, or None when depth and last price are stale."""
    side_price = quote.bid if long else quote.ask
    depth_age = _age(now, quote.depth_at)
    if (
        side_price is not None
        and side_price > 0
        and depth_age is not None
        and 0 <= depth_age <= cfg.depth_max_age_seconds
    ):
        return side_price, "depth"
    ltp_age = _age(now, quote.ltp_at)
    if (
        quote.ltp is not None
        and quote.ltp > 0
        and ltp_age is not None
        and 0 <= ltp_age <= cfg.ltp_max_age_seconds
    ):
        return quote.ltp, "ltp"
    return None


def exit_price(
    *,
    long: bool,
    step: int,
    quote: ExitQuote,
    now: datetime,
    exit_started_at: datetime,
    band: tuple[Decimal, Decimal] | None,
    estimate: tuple[Decimal, Decimal],
    tick: Decimal,
    cfg: ExitPricingConfig,
) -> ExitPrice | None:
    """Price of ladder ``step`` for a position of this side, or None to wait for a fresh quote."""
    low, high = band if band is not None else estimate  # both already tick-aligned, inward
    band_price = max(low if long else high, tick)
    offsets = cfg.ladder_offsets_pct
    if step >= len(offsets):
        return ExitPrice(band_price, "band", step, None, False)
    ref = reference_price(long=long, quote=quote, now=now, cfg=cfg)
    if ref is None:
        waited = (now - exit_started_at).total_seconds()
        if waited >= cfg.escalate_seconds:
            return ExitPrice(band_price, "band_stale", step, None, False)
        return None
    reference, basis = ref
    off = offsets[step] / 100
    raw = reference * (1 - off) if long else reference * (1 + off)
    price = _round(raw, tick, up=not long)
    clamped = False
    if band is not None and ((long and price < band_price) or (not long and price > band_price)):
        price, clamped = band_price, True
    return ExitPrice(max(price, tick), basis, step, reference, clamped)


__all__ = ["ExitPrice", "ExitQuote", "exit_price", "reference_price"]
