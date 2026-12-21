"""Spec v1.4 family ORB-T: ORB (v1.2 section 4) with trend, strength and exit rules (v1.4).

Every v1.2 ORB rule applies unchanged except where spec v1.4 section 3 says otherwise:

- Universe pre-filter (before the top-20 RVOL ranking): an instrument whose 0.6 x ATR14d is
  below the cost-floor stop distance cannot pass the cost rule with any stop, so it is dropped
  before ranking instead of being skipped at the signal.
- Daily trend: longs only if the previous close is above the 50-session average of daily
  closes and that average is above its value 10 sessions earlier; shorts the mirror.
- Relative strength: at the signal bar the stock's move from today's 09:15 open must beat the
  NIFTY 50's move from its 09:15 open (long), or trail it (short).
- No profit target. Exit is a tunable: ``time`` (v1.2 behaviour: stop or time exit),
  ``fail`` (quick-failure exit) or ``trail`` (trailing exit on closes). Values frozen.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal

from algot.domain.types import Bar, EntryProposal, ExitPlan, Side
from algot.risk.sizing import WIDTH_CAP_ATR
from algot.strategy.base import InstrumentDay, usable
from algot.strategy.orb import OrbParams, OrbStrategy, StopType, _Range

FAMILY = "orb_t"
SPEC = "1.4"
VERSION = f"{FAMILY}-{SPEC}"

# Frozen (spec v1.4 section 3).
SMA_SESSIONS = 50
SMA_SLOPE_LAG = 10
FAIL_BARS = 30
FAIL_R = 0.5
TRAIL_START_R = 1.0
TRAIL_R = 1.0

ExitType = Literal["time", "fail", "trail"]

EXIT_PLANS: dict[str, ExitPlan | None] = {
    "time": None,
    "fail": ExitPlan(fail_bars=FAIL_BARS, fail_r=FAIL_R),
    "trail": ExitPlan(trail_start_r=TRAIL_START_R, trail_r=TRAIL_R),
}


@dataclass(frozen=True, slots=True)
class OrbTParams:
    """Research tunables (spec v1.4 section 3.6). ``index_filter`` is frozen on."""

    n: int = 15
    k: float = 2.0
    stop: StopType = "or_mid"
    exit: ExitType = "time"
    index_filter: bool = True

    def key(self) -> str:
        return f"n={self.n},k={self.k:g},stop={self.stop},exit={self.exit}"

    def orb(self) -> OrbParams:
        return OrbParams(
            n=self.n, k=self.k, stop=self.stop, target="none", index_filter=self.index_filter
        )


ORBT_GRID: dict[str, tuple[object, ...]] = {
    "n": (5, 15, 30),
    # k fixed at v1.2's default (spec v1.4 s3.6, decided before any ORB-T count); A6 still
    # moves it to 1.6 and 2.4.
    "k": (2.0,),
    "stop": ("or_opposite", "or_mid", "atr"),
    "exit": ("time", "fail", "trail"),
}
ORBT_DEFAULTS = OrbTParams()


def trend_ok(inst: InstrumentDay, side: Side) -> bool | None:
    """Daily-trend rule; None when the history is too short (fail closed)."""
    if inst.sma50 is None or inst.sma50_lag10 is None:
        return None
    if side is Side.LONG:
        return inst.prev_close > inst.sma50 and inst.sma50 > inst.sma50_lag10
    return inst.prev_close < inst.sma50 and inst.sma50 < inst.sma50_lag10


def tradable_atr(inst: InstrumentDay) -> bool | None:
    """Can any stop pass both the cost floor and the width cap? None if unknown."""
    if inst.cost_floor_pct is None:
        return None
    return WIDTH_CAP_ATR * inst.atr_pct >= inst.cost_floor_pct


class OrbTStrategy(OrbStrategy):
    family = FAMILY
    version = VERSION

    def __init__(self, side: Side, params: OrbTParams) -> None:
        super().__init__(side, params.orb())
        self.t_params = params

    def _pre_rank_skip(self, inst: InstrumentDay) -> str | None:
        ok = tradable_atr(inst)
        if ok is None:
            return "cost_floor_unknown"
        if not ok:
            return "atr_below_cost_floor"
        return None

    def _propose(
        self, token: int, bar: Bar, rng: _Range, index_bar: Bar | None
    ) -> EntryProposal | None:
        inst = self._instruments[token]
        trend = trend_ok(inst, self.side)
        if trend is None:
            self._skip(token, "trend_missing")
            return None
        if not trend:
            self._skip(token, "trend")
            return None
        if (
            self._index_open is None
            or index_bar is None
            or not usable(index_bar)
            or self._index_open <= 0
        ):
            self._skip(token, "index_missing")
            return None
        stock_move = bar.close / rng.open - 1
        index_move = index_bar.close / self._index_open - 1
        strong = stock_move > index_move if self.side is Side.LONG else stock_move < index_move
        if not strong:
            self._skip(token, "relative_strength")
            return None
        p = super()._propose(token, bar, rng, index_bar)
        if p is None:
            return None
        features = {
            **p.features,
            "params": self.t_params.key(),
            "rel_strength": round(stock_move - index_move, 6),
        }
        return replace(
            p,
            family=FAMILY,
            target=None,
            exit_plan=EXIT_PLANS[self.t_params.exit],
            features=features,
        )


__all__ = [
    "EXIT_PLANS",
    "FAMILY",
    "ORBT_DEFAULTS",
    "ORBT_GRID",
    "VERSION",
    "OrbTParams",
    "OrbTStrategy",
    "tradable_atr",
    "trend_ok",
]
