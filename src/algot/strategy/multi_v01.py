"""Gap-and-go (C) and previous-day breakout (D), multi-strategy spec v0.1 section 9.

Research only. Separate from the frozen v1.3 G1/G2 families: different definitions, not
registered in ``backtest/families.py`` and never wired into the paper engine. Numbers are
frozen (chosen by judgement, not tested). The cost floor and width cap are applied by the
runner's sizing step per liquidity bucket, as for ORB; exits and sizing are ORB's.
Interpretation choices (flag for review): no index filter (it is an ORB entry rule, not an
exit or sizing rule); band distance and short eligibility as ORB; ranking priority is the
volume ratio; the 20-day baseline needs at least 17 complete sessions.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from datetime import date, datetime, time

from algot.domain.ticks import round_to_tick
from algot.domain.types import Bar, EntryProposal, Side
from algot.strategy.base import (
    ENTRY_CHASE,
    TIME_EXIT,
    InstrumentDay,
    bar_index,
    close_index,
    usable,
)

GAP_FAMILY = "gap_go_v01"
PDB_FAMILY = "pdb_v01"
VERSION = "multi-strategy-v0.1"

# Gap-and-go (C), section 9.
GAP_MIN, GAP_MAX = 0.01, 0.04
RANGE_BARS = 15  # 09:15 to 09:30
GAP_LAST_CLOSE = time(10, 30)
VOL_MULT = 1.5
# Previous-day breakout (D), section 9.
PDB_LAST_CLOSE = time(11, 30)
PDB_STOP_PCT = 0.01
PDB_BACK_INSIDE_PCT = 0.0025


def _limit(ref: float, long: bool, tick: int) -> float:
    return round_to_tick(
        ref * (1 + ENTRY_CHASE) if long else ref * (1 - ENTRY_CHASE), tick, up=long
    )


def _proposal(
    family: str,
    inst: InstrumentDay,
    side: Side,
    bar: Bar,
    stop: float,
    priority: float,
    features: dict[str, object],
) -> EntryProposal | None:
    long = side is Side.LONG
    tick = inst.tick_paise
    stop = round_to_tick(stop, tick, up=not long)
    ref = bar.close
    if (long and stop >= ref) or (not long and stop <= ref):
        return None
    off = inst.stop_limit_offset()
    return EntryProposal(
        family=family,
        token=inst.token,
        side=side,
        signal_ts=bar.ts,
        ref_price=ref,
        limit_price=_limit(ref, long, tick),
        stop_trigger=stop,
        stop_limit=round_to_tick(stop * (1 - off) if long else stop * (1 + off), tick, up=not long),
        target=None,
        time_exit=TIME_EXIT[side],
        priority=priority,
        features={**features, "version": VERSION},
    )


class GapAndGoStrategy:
    family = GAP_FAMILY
    version = VERSION

    def __init__(self, side: Side) -> None:
        self.side = side
        self.skips: Counter[str] = Counter()
        self._inst: Mapping[int, InstrumentDay] = {}
        self._bars: dict[int, list[Bar]] = {}
        self._cand: dict[int, tuple[float, float, float]] = {}  # high, low, volume ratio
        self._done: set[int] = set()
        self._last = close_index(GAP_LAST_CLOSE)

    def start_day(self, day: date, instruments: Mapping[int, InstrumentDay]) -> None:
        self._inst = instruments
        self._bars = {t: [] for t in instruments}
        self._cand = {}
        self._done = set()

    def on_bar_close(
        self, ts: datetime, bars: Mapping[int, Bar], index_bar: Bar | None
    ) -> list[EntryProposal]:
        idx = bar_index(ts)
        if idx < RANGE_BARS:
            for token, bar in bars.items():
                if token in self._bars:
                    self._bars[token].append(bar)
            if idx == RANGE_BARS - 1:
                self._select()
            return []
        if idx > self._last:
            return []
        out: list[EntryProposal] = []
        for token in sorted(self._cand):
            got_bar = bars.get(token)
            if token in self._done or got_bar is None or not usable(got_bar):
                continue
            bar = got_bar
            high, low, ratio = self._cand[token]
            long = self.side is Side.LONG
            if not (bar.close > high if long else bar.close < low):
                continue
            self._done.add(token)
            inst = self._inst[token]
            if not inst.band_ok(bar.close):
                self.skips["band_distance"] += 1
                continue
            if not long and not inst.short_eligible:
                self.skips["short_ineligible"] += 1
                continue
            stop = low - inst.tick if long else high + inst.tick
            p = _proposal(
                GAP_FAMILY,
                inst,
                self.side,
                bar,
                stop,
                ratio,
                {"range_high": high, "range_low": low, "vol_ratio": round(ratio, 4)},
            )
            if p is None:
                self.skips["stop_wrong_side"] += 1
            else:
                out.append(p)
        out.sort(key=lambda p: (-p.priority, p.token))
        return out

    def _select(self) -> None:
        for token, inst in self._inst.items():
            got = self._bars.get(token, [])
            if (
                len(got) != RANGE_BARS
                or any(not usable(b) for b in got)
                or bar_index(got[0].ts) != 0
            ):
                self.skips["range_incomplete"] += 1
                continue
            base = inst.vol_baseline_20
            if base is None or base[RANGE_BARS - 1] <= 0:
                self.skips["no_volume_baseline"] += 1
                continue
            gap = got[0].open / inst.prev_close - 1
            if not GAP_MIN <= abs(gap) <= GAP_MAX:
                continue
            if (gap > 0) != (self.side is Side.LONG):
                continue
            ratio = sum(b.volume for b in got) / base[RANGE_BARS - 1]
            if ratio < VOL_MULT:
                self.skips["volume_below"] += 1
                continue
            self._cand[token] = (max(b.high for b in got), min(b.low for b in got), ratio)
        self._bars = {}


class PreviousDayBreakoutStrategy:
    family = PDB_FAMILY
    version = VERSION

    def __init__(self, side: Side) -> None:
        self.side = side
        self.skips: Counter[str] = Counter()
        self._inst: Mapping[int, InstrumentDay] = {}
        self._cum: dict[int, int] = {}
        self._done: set[int] = set()
        self._first = close_index(time(9, 30))
        self._last = close_index(PDB_LAST_CLOSE)

    def start_day(self, day: date, instruments: Mapping[int, InstrumentDay]) -> None:
        self._inst = instruments
        self._cum = {t: 0 for t in instruments}
        self._done = set()

    def on_bar_close(
        self, ts: datetime, bars: Mapping[int, Bar], index_bar: Bar | None
    ) -> list[EntryProposal]:
        idx = bar_index(ts)
        for token, bar in bars.items():
            if token in self._cum and usable(bar):
                self._cum[token] += bar.volume
        if idx < self._first or idx > self._last:
            return []
        out: list[EntryProposal] = []
        long = self.side is Side.LONG
        for token in sorted(self._inst):
            got_bar = bars.get(token)
            if token in self._done or got_bar is None or not usable(got_bar):
                continue
            bar = got_bar
            inst = self._inst[token]
            level = inst.prev_high if long else inst.prev_low
            if level is None or not (bar.close > level if long else bar.close < level):
                continue
            self._done.add(token)  # first break only
            base = inst.vol_baseline_20
            if base is None or base[idx] <= 0:
                self.skips["no_volume_baseline"] += 1
                continue
            ratio = self._cum[token] / base[idx]
            if ratio < VOL_MULT:
                self.skips["volume_below"] += 1
                continue
            if not inst.band_ok(bar.close):
                self.skips["band_distance"] += 1
                continue
            if not long and not inst.short_eligible:
                self.skips["short_ineligible"] += 1
                continue
            ref = bar.close
            if long:  # the further (lower) of 1.0% below entry or 0.25% back inside the range
                stop = min(ref * (1 - PDB_STOP_PCT), level * (1 - PDB_BACK_INSIDE_PCT))
            else:
                stop = max(ref * (1 + PDB_STOP_PCT), level * (1 + PDB_BACK_INSIDE_PCT))
            p = _proposal(
                PDB_FAMILY,
                inst,
                self.side,
                bar,
                stop,
                ratio,
                {"prev_level": level, "vol_ratio": round(ratio, 4)},
            )
            if p is None:
                self.skips["stop_wrong_side"] += 1
            else:
                out.append(p)
        out.sort(key=lambda p: (-p.priority, p.token))
        return out


__all__ = ["GAP_FAMILY", "PDB_FAMILY", "VERSION", "GapAndGoStrategy", "PreviousDayBreakoutStrategy"]
