"""G1 gap-and-go and G2 previous-day range breakout (M0 spec v1.3, sections 3 and 4).

Pure strategies: closed bars in, entry proposals out. Common rules (order construction,
index filter, band distance, short eligibility, time exits, one trade per instrument per day)
are v1.2's, as ORB applies them. Sizing, the cost floor and the width cap live in the runner.

Interpretation choices (spec silent; flagged for review in docs/backtest.md):
- G1 ranks every instrument that passes the gap, gap cap, RVOL_5 and gap-holds tests, both
  sides together, keeps the top 20 by RVOL_5, then each side keeps its own (as ORB).
- G1 "no first-5 bar closes below the previous close" uses the bar closes, not lows.
- G2 signals on the first closed bar in the window where the close is beyond the previous
  extreme AND RVOL_cum(t) >= k. A breaking bar below the volume threshold does not use up the
  instrument for the day; one that passes the volume test and then fails the index, band or
  short-eligibility filter does (the one trade per day is spent on a signal, as in ORB).
- G2 RVOL_cum uses bar index t cumulative volume over the 14-session baseline (v1.2 s5.2).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Literal

from algot.domain.ticks import round_to_tick
from algot.domain.types import Bar, EntryProposal, Side
from algot.strategy.base import (
    ENTRY_CHASE,
    SPEC_VERSION,
    TIME_EXIT,
    InstrumentDay,
    bar_index,
    close_index,
    usable,
)

G1_FAMILY = "g1"
G2_FAMILY = "g2"

# Frozen (spec v1.3 sections 2, 3.3, 3.4, 4.3, 4.4).
FIRST_N = 5  # first-5 range, bars 09:15 to 09:19
MAX_ABS_GAP = 0.08
TOP_N = 20
ATR_STOP_MULT = 0.25
G1_LATEST_CLOSE = time(10, 15)
G2_EARLIEST_CLOSE = time(9, 30)
G2_LATEST_CLOSE = time(11, 30)

G1StopType = Literal["range_opposite", "range_mid", "atr"]
TargetType = Literal["none", "2R"]


@dataclass(frozen=True, slots=True)
class G1Params:
    """G1 tunables (spec 3.7). ``index_filter`` is a diagnostic switch, frozen on."""

    g: float = 0.02
    k: float = 2.0
    stop: G1StopType = "range_mid"
    target: TargetType = "none"
    index_filter: bool = True

    def key(self) -> str:
        return f"g={self.g:g},k={self.k:g},stop={self.stop},target={self.target}"


@dataclass(frozen=True, slots=True)
class G2Params:
    """G2 tunables (spec 4.6)."""

    k: float = 1.5
    s: float = 0.35
    target: TargetType = "none"
    index_filter: bool = True

    def key(self) -> str:
        return f"k={self.k:g},s={self.s:g},target={self.target}"


G1_GRID: dict[str, tuple[object, ...]] = {
    "g": (0.01, 0.02, 0.03),
    "k": (2.0, 3.0),
    "stop": ("range_opposite", "range_mid", "atr"),
    "target": ("none", "2R"),
}
G2_GRID: dict[str, tuple[object, ...]] = {
    "k": (1.0, 1.5, 2.0),
    "s": (0.25, 0.35, 0.5),
    "target": ("none", "2R"),
}
G1_DEFAULTS = G1Params()
G2_DEFAULTS = G2Params()


class _Base:
    """Shared plumbing: index filter and the common entry filters."""

    side: Side
    skips: Counter[str]
    why: dict[int, str]
    _index_open: float | None

    def _index_ok(self, index_bar: Bar | None, filter_on: bool) -> bool | None:
        if not filter_on:
            return True
        if self._index_open is None or index_bar is None or not usable(index_bar):
            return None
        if self.side is Side.LONG:
            return index_bar.close > self._index_open
        return index_bar.close < self._index_open

    def _skip(self, token: int, reason: str) -> None:
        self.skips[reason] += 1
        self.why[token] = reason

    def _common_ok(
        self, token: int, inst: InstrumentDay, bar: Bar, index_bar: Bar | None, filter_on: bool
    ) -> bool:
        idx_ok = self._index_ok(index_bar, filter_on)
        if idx_ok is None:
            self._skip(token, "index_missing")
            return False
        if not idx_ok:
            self._skip(token, "index_direction")
            return False
        if not inst.band_ok(bar.close):
            self._skip(token, "band_distance")
            return False
        if self.side is Side.SHORT and not inst.short_eligible:
            self._skip(token, "short_ineligible")
            return False
        return True

    def _proposal(
        self,
        family: str,
        version: str,
        token: int,
        inst: InstrumentDay,
        bar: Bar,
        stop: float,
        target_kind: TargetType,
        priority: float,
        features: dict[str, object],
    ) -> EntryProposal | None:
        long = self.side is Side.LONG
        tick = inst.tick_paise
        ref = bar.close
        stop = round_to_tick(stop, tick, up=not long)
        if (long and stop >= ref) or (not long and stop <= ref):
            self._skip(token, "stop_wrong_side")
            return None
        r = abs(ref - stop)
        target = None
        if target_kind == "2R":
            target = ref + 2 * r if long else ref - 2 * r
        off = inst.stop_limit_offset()
        self.why[token] = "proposed"
        return EntryProposal(
            family=family,
            token=token,
            side=self.side,
            signal_ts=bar.ts,
            ref_price=ref,
            limit_price=round_to_tick(
                ref * (1 + ENTRY_CHASE) if long else ref * (1 - ENTRY_CHASE), tick, up=long
            ),
            stop_trigger=stop,
            stop_limit=round_to_tick(
                stop * (1 - off) if long else stop * (1 + off), tick, up=not long
            ),
            target=target,
            time_exit=TIME_EXIT[self.side],
            priority=priority,
            features={**features, "atr": round(inst.atr, 4), "version": version},
        )


@dataclass(slots=True)
class _Range:
    high: float
    low: float
    rvol: float
    gap: float


class G1GapAndGoStrategy(_Base):
    family = G1_FAMILY
    version = f"g1-{SPEC_VERSION}"

    def __init__(self, side: Side, params: G1Params) -> None:
        self.side = side
        self.params = params
        self.skips: Counter[str] = Counter()
        self.why: dict[int, str] = {}
        self._instruments: Mapping[int, InstrumentDay] = {}
        self._bars: dict[int, list[Bar]] = {}
        self._cand: dict[int, _Range] = {}
        self._done: set[int] = set()
        self._index_open: float | None = None
        self._last = close_index(G1_LATEST_CLOSE)

    def start_day(self, day: date, instruments: Mapping[int, InstrumentDay]) -> None:
        self._instruments = instruments
        self._bars = {t: [] for t in instruments}
        self._cand = {}
        self._done = set()
        self.why = {}
        self._index_open = None

    def on_bar_close(
        self, ts: datetime, bars: Mapping[int, Bar], index_bar: Bar | None
    ) -> list[EntryProposal]:
        idx = bar_index(ts)
        if idx == 0 and index_bar is not None and usable(index_bar):
            self._index_open = index_bar.open
        if idx < FIRST_N:
            for token, bar in bars.items():
                if token in self._bars:
                    self._bars[token].append(bar)
            if idx == FIRST_N - 1:
                self._rank()
            return []
        if idx > self._last:
            return []
        out: list[EntryProposal] = []
        long = self.side is Side.LONG
        for token in sorted(self._cand):
            got = bars.get(token)
            if token in self._done or got is None or not usable(got):
                continue
            rng = self._cand[token]
            if not (got.close > rng.high if long else got.close < rng.low):
                continue
            self._done.add(token)  # first breakout only
            inst = self._instruments[token]
            if not self._common_ok(token, inst, got, index_bar, self.params.index_filter):
                continue
            t = inst.tick
            if self.params.stop == "range_opposite":
                stop = rng.low - t if long else rng.high + t
            elif self.params.stop == "range_mid":
                mid = round_to_tick((rng.high + rng.low) / 2, inst.tick_paise, up=not long)
                stop = mid - t if long else mid + t
            else:
                dist = ATR_STOP_MULT * inst.atr
                stop = got.close - dist if long else got.close + dist
            p = self._proposal(
                G1_FAMILY,
                self.version,
                token,
                inst,
                got,
                stop,
                self.params.target,
                rng.rvol,
                {
                    "rvol_5": round(rng.rvol, 4),
                    "range_high": rng.high,
                    "range_low": rng.low,
                    "gap": round(rng.gap, 6),
                    "params": self.params.key(),
                },
            )
            if p is not None:
                out.append(p)
        out.sort(key=lambda p: (-p.priority, p.token))
        return out

    def _rank(self) -> None:
        ranked: list[tuple[float, int, _Range, Side]] = []
        for token, inst in self._instruments.items():
            got = self._bars.get(token, [])
            if len(got) != FIRST_N or any(not usable(b) for b in got) or bar_index(got[0].ts) != 0:
                self._skip(token, "range_incomplete")
                continue
            base = inst.rvol_baseline
            if base is None or base[FIRST_N - 1] <= 0:
                self._skip(token, "no_rvol")
                continue
            gap = got[0].open / inst.prev_close - 1
            if abs(gap) < self.params.g:
                self.why[token] = "gap_below_g"
                continue
            if abs(gap) > MAX_ABS_GAP:
                self._skip(token, "gap_cap")
                continue
            rvol = sum(b.volume for b in got) / base[FIRST_N - 1]
            if rvol < self.params.k:
                self.why[token] = "rvol_below_k"
                continue
            up = gap > 0
            held = (
                all(b.close >= inst.prev_close for b in got) and got[-1].close > got[0].open
                if up
                else all(b.close <= inst.prev_close for b in got) and got[-1].close < got[0].open
            )
            if not held:
                self.why[token] = "gap_not_held"
                continue
            rng = _Range(
                high=max(b.high for b in got), low=min(b.low for b in got), rvol=rvol, gap=gap
            )
            ranked.append((-rvol, token, rng, Side.LONG if up else Side.SHORT))
        ranked.sort(key=lambda r: (r[0], r[1]))
        for _, token, _rng, _side in ranked[TOP_N:]:
            self.why[token] = "outside_top_n"
        for _, token, rng, direction in ranked[:TOP_N]:
            if direction is self.side:
                self._cand[token] = rng
            else:
                self.why[token] = "other_direction"
        self._bars = {}

    def describe(self, token: int) -> str:
        if token in self.why:
            return self.why[token]
        if token in self._cand:
            return "no_breakout"
        return "not_in_universe" if token not in self._instruments else "no_first5"


class G2PreviousDayBreakoutStrategy(_Base):
    family = G2_FAMILY
    version = f"g2-{SPEC_VERSION}"

    def __init__(self, side: Side, params: G2Params) -> None:
        self.side = side
        self.params = params
        self.skips: Counter[str] = Counter()
        self.why: dict[int, str] = {}
        self._instruments: Mapping[int, InstrumentDay] = {}
        self._cum: dict[int, int] = {}
        self._open_inside: dict[int, bool] = {}
        self._done: set[int] = set()
        self._index_open: float | None = None
        self._first = close_index(G2_EARLIEST_CLOSE)
        self._last = close_index(G2_LATEST_CLOSE)

    def start_day(self, day: date, instruments: Mapping[int, InstrumentDay]) -> None:
        self._instruments = instruments
        self._cum = {t: 0 for t in instruments}
        self._open_inside = {}
        self._done = set()
        self.why = {}
        self._index_open = None

    def on_bar_close(
        self, ts: datetime, bars: Mapping[int, Bar], index_bar: Bar | None
    ) -> list[EntryProposal]:
        idx = bar_index(ts)
        if idx == 0:
            if index_bar is not None and usable(index_bar):
                self._index_open = index_bar.open
            for token, bar in bars.items():
                inst = self._instruments.get(token)
                if inst is None or not usable(bar):
                    continue
                lo, hi = inst.prev_low, inst.prev_high
                if lo is None or hi is None:
                    self._skip(token, "no_prev_range")
                    continue
                self._open_inside[token] = lo < bar.open < hi
        for token, bar in bars.items():
            if token in self._cum and usable(bar):
                self._cum[token] += bar.volume
        if idx < self._first or idx > self._last:
            return []
        out: list[EntryProposal] = []
        long = self.side is Side.LONG
        for token in sorted(self._open_inside):
            got = bars.get(token)
            if not self._open_inside[token] or token in self._done:
                continue
            if got is None or not usable(got):
                continue
            inst = self._instruments[token]
            level = inst.prev_high if long else inst.prev_low
            if level is None or not (got.close > level if long else got.close < level):
                continue
            base = inst.rvol_baseline
            if base is None or base[idx] <= 0:
                self.why[token] = "no_rvol"
                continue
            rvol = self._cum[token] / base[idx]
            if rvol < self.params.k:
                self.why[token] = "rvol_below_k"
                continue
            self._done.add(token)
            if not self._common_ok(token, inst, got, index_bar, self.params.index_filter):
                continue
            off = self.params.s * inst.atr + inst.tick
            stop = level - off if long else level + off
            p = self._proposal(
                G2_FAMILY,
                self.version,
                token,
                inst,
                got,
                stop,
                self.params.target,
                rvol,
                {
                    "rvol_cum": round(rvol, 4),
                    "prev_level": level,
                    "params": self.params.key(),
                },
            )
            if p is not None:
                out.append(p)
        out.sort(key=lambda p: (-p.priority, p.token))
        return out

    def describe(self, token: int) -> str:
        if token in self.why:
            return self.why[token]
        if token not in self._instruments:
            return "not_in_universe"
        if self._open_inside.get(token) is False:
            return "open_outside_range"
        return "no_breakout"


__all__ = [
    "G1_DEFAULTS",
    "G1_FAMILY",
    "G1_GRID",
    "G2_DEFAULTS",
    "G2_FAMILY",
    "G2_GRID",
    "G1GapAndGoStrategy",
    "G1Params",
    "G2Params",
    "G2PreviousDayBreakoutStrategy",
]
