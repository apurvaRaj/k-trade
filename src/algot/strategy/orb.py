"""ORB: opening-range breakout on stocks in play (M0 spec v1.2, section 4)."""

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

FAMILY = "orb"
VERSION = f"orb-{SPEC_VERSION}"

# Frozen (spec 4.2, 4.3, 4.5, 9.2).
LATEST_SIGNAL_CLOSE = time(11, 0)
MAX_ABS_GAP = 0.08
TOP_N = 20
ATR_STOP_MULT = 0.25

StopType = Literal["or_opposite", "or_mid", "atr"]
TargetType = Literal["none", "2R"]


@dataclass(frozen=True, slots=True)
class OrbParams:
    """Research tunables (spec 9.1). ``index_filter`` is a diagnostic switch, frozen on."""

    n: int = 15
    k: float = 2.0
    stop: StopType = "or_mid"
    target: TargetType = "none"
    index_filter: bool = True

    def key(self) -> str:
        return f"n={self.n},k={self.k:g},stop={self.stop},target={self.target}"


ORB_GRID: dict[str, tuple[object, ...]] = {
    "n": (5, 15, 30),
    "k": (1.5, 2.0, 3.0),
    "stop": ("or_opposite", "or_mid", "atr"),
    "target": ("none", "2R"),
}
ORB_DEFAULTS = OrbParams()


@dataclass(slots=True)
class _Range:
    high: float
    low: float
    open: float
    close: float
    rvol: float


class OrbStrategy:
    family = FAMILY
    version = VERSION

    def __init__(self, side: Side, params: OrbParams) -> None:
        if params.n < 1:
            raise ValueError("opening range must be at least one minute")
        self.side = side
        self.params = params
        self.skips: Counter[str] = Counter()
        # Per-instrument reason for the day (diagnostics only, never read by the rules).
        self.why: dict[int, str] = {}
        self._instruments: Mapping[int, InstrumentDay] = {}
        self._or_bars: dict[int, list[Bar]] = {}
        self._candidates: dict[int, _Range] = {}
        self._done: set[int] = set()
        self._index_open: float | None = None
        self._ranked = False
        self._last_idx = close_index(LATEST_SIGNAL_CLOSE)

    def start_day(self, day: date, instruments: Mapping[int, InstrumentDay]) -> None:
        self._instruments = instruments
        self._or_bars = {t: [] for t in instruments}
        self._candidates = {}
        self._done = set()
        self.why = {}
        self._index_open = None
        self._ranked = False

    def on_bar_close(
        self, ts: datetime, bars: Mapping[int, Bar], index_bar: Bar | None
    ) -> list[EntryProposal]:
        idx = bar_index(ts)
        if idx == 0 and index_bar is not None and usable(index_bar):
            self._index_open = index_bar.open
        n = self.params.n
        if idx < n:
            for token, bar in bars.items():
                if token in self._or_bars:
                    self._or_bars[token].append(bar)
            if idx == n - 1:
                self._rank()
            return []
        if not self._ranked:  # session started late: no opening range today
            self._ranked = True
        if idx > self._last_idx:
            return []
        proposals: list[EntryProposal] = []
        for token in sorted(self._candidates):
            if token in self._done:
                continue
            got = bars.get(token)
            if got is None or not usable(got):
                continue
            bar = got
            rng = self._candidates[token]
            broke = bar.close > rng.high if self.side is Side.LONG else bar.close < rng.low
            if not broke:
                continue
            self._done.add(token)  # first breakout only (spec 4.4 trigger)
            proposal = self._propose(token, bar, rng, index_bar)
            if proposal is not None:
                proposals.append(proposal)
        proposals.sort(key=lambda p: (-p.priority, p.token))
        return proposals

    # ---------------------------------------------------------------- internals

    def _rank(self) -> None:
        self._ranked = True
        n = self.params.n
        ranked: list[tuple[float, int, _Range, Side]] = []
        for token, inst in self._instruments.items():
            bars = self._or_bars.get(token, [])
            if len(bars) != n or any(not usable(b) for b in bars) or bar_index(bars[0].ts) != 0:
                self._skip(token, "or_incomplete")
                continue
            pre = self._pre_rank_skip(inst)
            if pre is not None:
                self._skip(token, pre)
                continue
            if inst.rvol_baseline is None:
                self._skip(token, "no_rvol")
                continue
            base = inst.rvol_baseline[n - 1]
            if base <= 0:
                self._skip(token, "no_rvol")
                continue
            rvol = sum(b.volume for b in bars) / base
            gap = bars[0].open / inst.prev_close - 1
            o, c = bars[0].open, bars[-1].close
            if c == o:
                self._skip(token, "or_flat")
                continue
            direction = Side.LONG if c > o else Side.SHORT
            if abs(gap) > MAX_ABS_GAP:
                self._skip(token, "gap")
                continue
            if rvol < self.params.k:
                self.why[token] = "rvol_below_k"
                continue
            rng = _Range(
                high=max(b.high for b in bars),
                low=min(b.low for b in bars),
                open=o,
                close=c,
                rvol=rvol,
            )
            ranked.append((-rvol, token, rng, direction))
        ranked.sort(key=lambda r: (r[0], r[1]))
        for _, token, _rng, _dir in ranked[TOP_N:]:
            self.why[token] = "outside_top_n"
        for _, token, rng, direction in ranked[:TOP_N]:
            if direction is self.side:
                self._candidates[token] = rng
            else:
                self.why[token] = "other_direction"
        self._or_bars = {}

    def _pre_rank_skip(self, inst: InstrumentDay) -> str | None:
        """Hook for later spec versions: a reason to drop an instrument before ranking.

        ORB (v1.2) drops nothing here.
        """
        return None

    def _skip(self, token: int, reason: str) -> None:
        self.skips[reason] += 1
        self.why[token] = reason

    def describe(self, token: int) -> str:
        """Why an instrument did or did not signal today (diagnostics only)."""
        if token in self.why:
            return self.why[token]
        if token in self._candidates:
            return "no_breakout"  # candidate, but no close beyond the range by 11:00
        if token not in self._instruments:
            return "not_in_universe"
        return "no_opening_range"

    def _index_ok(self, index_bar: Bar | None) -> bool | None:
        if not self.params.index_filter:
            return True
        if self._index_open is None or index_bar is None or not usable(index_bar):
            return None
        if self.side is Side.LONG:
            return index_bar.close > self._index_open
        return index_bar.close < self._index_open

    def _propose(
        self, token: int, bar: Bar, rng: _Range, index_bar: Bar | None
    ) -> EntryProposal | None:
        inst = self._instruments[token]
        long = self.side is Side.LONG
        idx_ok = self._index_ok(index_bar)
        if idx_ok is None:
            self._skip(token, "index_missing")
            return None
        if not idx_ok:
            self._skip(token, "index_direction")
            return None
        if not inst.band_ok(bar.close):
            self._skip(token, "band_distance")
            return None
        if not long and not inst.short_eligible:
            self._skip(token, "short_ineligible")
            return None
        tick = inst.tick_paise
        t = inst.tick
        ref = bar.close
        if self.params.stop == "or_opposite":
            stop = rng.low - t if long else rng.high + t
        elif self.params.stop == "or_mid":
            mid = (rng.high + rng.low) / 2
            stop = round_to_tick(mid, tick, up=not long) + (-t if long else t)
        else:
            dist = ATR_STOP_MULT * inst.atr
            stop = round_to_tick(ref - dist if long else ref + dist, tick, up=not long)
        stop = round_to_tick(stop, tick, up=not long)
        if (long and stop >= ref) or (not long and stop <= ref):
            self._skip(token, "stop_wrong_side")
            return None
        r = abs(ref - stop)
        target = None
        if self.params.target == "2R":
            target = ref + 2 * r if long else ref - 2 * r
        off = inst.stop_limit_offset()
        self.why[token] = "proposed"
        return EntryProposal(
            family=FAMILY,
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
            priority=rng.rvol,
            features={
                "rvol_or": round(rng.rvol, 4),
                "or_high": rng.high,
                "or_low": rng.low,
                "gap": round(rng.open / inst.prev_close - 1, 6),
                "atr": round(inst.atr, 4),
                "params": self.params.key(),
            },
        )


__all__ = ["FAMILY", "ORB_DEFAULTS", "ORB_GRID", "VERSION", "OrbParams", "OrbStrategy"]
