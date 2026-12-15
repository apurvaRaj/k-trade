"""VWAP pullback continuation (M0 spec v1.2, section 5).

Per instrument-day and side: IDLE -> ARMED -> TOUCHED -> signal, or back. One proposal per
instrument per day; after it, or after the data falls below 95% complete, the instrument is
done for the day.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time
from enum import Enum
from typing import Literal

from algot.domain.ticks import round_to_tick
from algot.domain.types import Bar, EntryProposal, Side
from algot.strategy.base import (
    ENTRY_CHASE,
    SESSION_BARS,
    SPEC_VERSION,
    TIME_EXIT,
    InstrumentDay,
    bar_index,
    close_index,
    usable,
)

FAMILY = "vwap"
VERSION = f"vwap-{SPEC_VERSION}"

# Frozen (spec 5.2, 5.3, 9.2).
EARLIEST_SIGNAL_CLOSE = time(10, 0)
LATEST_SIGNAL_CLOSE = time(14, 0)
TREND_WINDOW = 30
EXTENSION_BANDS = 3.0
TRIGGER_BARS = 5
MIN_COMPLETE = 0.95

TargetType = Literal["1.5R", "2R", "extreme"]


@dataclass(frozen=True, slots=True)
class VwapParams:
    beta: float = 0.10
    k_v: float = 1.5
    m: int = 25
    target: TargetType = "2R"
    index_filter: bool = True

    def key(self) -> str:
        return f"beta={self.beta:g},k_v={self.k_v:g},m={self.m},target={self.target}"


VWAP_GRID: dict[str, tuple[object, ...]] = {
    "beta": (0.05, 0.10, 0.15),
    "k_v": (1.0, 1.5, 2.0),
    "m": (20, 25),
    "target": ("1.5R", "2R", "extreme"),
}
VWAP_DEFAULTS = VwapParams()


class _State(Enum):
    IDLE = 0
    ARMED = 1
    TOUCHED = 2


@dataclass(slots=True)
class _Track:
    pv: float = 0.0
    vol: float = 0.0
    cum_volume: int = 0
    usable_bars: int = 0
    vwap: list[float | None] = field(default_factory=lambda: [None] * SESSION_BARS)
    side_of_vwap: list[bool] = field(default_factory=lambda: [False] * SESSION_BARS)
    bars: list[Bar | None] = field(default_factory=lambda: [None] * SESSION_BARS)
    state: _State = _State.IDLE
    peak: _State = _State.IDLE  # furthest state reached today (diagnostics only)
    touch_idx: int = -1
    session_extreme: float | None = None
    done: bool = False


class VwapPullbackStrategy:
    family = FAMILY
    version = VERSION

    def __init__(self, side: Side, params: VwapParams) -> None:
        if not 1 <= params.m <= TREND_WINDOW:
            raise ValueError("m must be between 1 and the 30-bar trend window")
        self.side = side
        self.params = params
        self.skips: Counter[str] = Counter()
        # Per-instrument reason for the day (diagnostics only, never read by the rules).
        self.why: dict[int, str] = {}
        self._instruments: Mapping[int, InstrumentDay] = {}
        self._tracks: dict[int, _Track] = {}
        self._index_open: float | None = None
        self._first = close_index(EARLIEST_SIGNAL_CLOSE)
        self._last = close_index(LATEST_SIGNAL_CLOSE)

    def start_day(self, day: date, instruments: Mapping[int, InstrumentDay]) -> None:
        self._instruments = instruments
        self._tracks = {t: _Track() for t in instruments}
        self.why = {}
        self._index_open = None

    def on_bar_close(
        self, ts: datetime, bars: Mapping[int, Bar], index_bar: Bar | None
    ) -> list[EntryProposal]:
        idx = bar_index(ts)
        if not 0 <= idx < SESSION_BARS:
            return []
        if idx == 0 and index_bar is not None and usable(index_bar):
            self._index_open = index_bar.open
        long = self.side is Side.LONG
        proposals: list[EntryProposal] = []
        for token in sorted(self._tracks):
            tr = self._tracks[token]
            if tr.done:
                continue
            bar = bars.get(token)
            self._update(tr, idx, bar, long)
            if tr.usable_bars < MIN_COMPLETE * (idx + 1):
                tr.done = True
                self._skip(token, "data_incomplete")
                continue
            if bar is None or not usable(bar):
                continue
            proposal = self._step(token, tr, idx, bar, long, index_bar)
            if proposal is not None:
                proposals.append(proposal)
        proposals.sort(key=lambda p: (-p.priority, p.token))
        return proposals

    # ---------------------------------------------------------------- internals

    def _update(self, tr: _Track, idx: int, bar: Bar | None, long: bool) -> None:
        if bar is None:
            return
        tr.bars[idx] = bar
        if usable(bar):
            tr.usable_bars += 1
        if bar.volume > 0:
            tp = (bar.high + bar.low + bar.close) / 3
            tr.pv += tp * bar.volume
            tr.vol += bar.volume
        tr.cum_volume += bar.volume
        if tr.vol > 0:
            v = tr.pv / tr.vol
            tr.vwap[idx] = v
            tr.side_of_vwap[idx] = bar.close > v if long else bar.close < v
        ext = bar.high if long else bar.low
        if tr.session_extreme is None:
            tr.session_extreme = ext
        else:
            tr.session_extreme = (
                max(tr.session_extreme, ext) if long else min(tr.session_extreme, ext)
            )

    def _rvol(self, token: int, tr: _Track, idx: int) -> float | None:
        base = self._instruments[token].rvol_baseline
        if base is None or base[idx] <= 0:
            return None
        return tr.cum_volume / base[idx]

    def _armed_now(self, token: int, tr: _Track, idx: int, b: float, long: bool) -> bool:
        if idx < TREND_WINDOW:
            return False
        v_now, v_then = tr.vwap[idx], tr.vwap[idx - TREND_WINDOW]
        if v_now is None or v_then is None:
            return False
        if (v_now <= v_then) if long else (v_now >= v_then):
            return False
        window = range(idx - TREND_WINDOW + 1, idx + 1)
        if sum(1 for i in window if tr.side_of_vwap[i]) < self.params.m:
            return False
        present = [x for x in (tr.bars[i] for i in window) if x is not None]
        if long:
            extended = max(x.high for x in present) >= v_now + EXTENSION_BANDS * b
        else:
            extended = min(x.low for x in present) <= v_now - EXTENSION_BANDS * b
        if not extended:
            return False
        rvol = self._rvol(token, tr, idx)
        return rvol is not None and rvol >= self.params.k_v

    def _step(
        self, token: int, tr: _Track, idx: int, bar: Bar, long: bool, index_bar: Bar | None
    ) -> EntryProposal | None:
        inst = self._instruments[token]
        b = self.params.beta * inst.atr
        v = tr.vwap[idx]
        if v is None:
            return None
        if tr.state is not _State.IDLE:
            invalid = bar.close < v - b if long else bar.close > v + b
            if invalid:
                tr.state = _State.IDLE
                tr.touch_idx = -1
                return None
        if tr.state is _State.IDLE:
            if self._armed_now(token, tr, idx, b, long):
                tr.state = _State.ARMED
                if tr.peak is _State.IDLE:
                    tr.peak = _State.ARMED
            return None
        if tr.state is _State.ARMED:
            if long:
                touched = bar.low <= v + b and bar.close >= v - b
            else:
                touched = bar.high >= v - b and bar.close <= v + b
            if touched:
                tr.state = _State.TOUCHED
                tr.peak = _State.TOUCHED
                tr.touch_idx = idx
            return None
        # TOUCHED
        if idx - tr.touch_idx > TRIGGER_BARS:
            tr.state = _State.ARMED
            tr.touch_idx = -1
            return None
        prev = tr.bars[idx - 1]
        if prev is None or not usable(prev):
            return None
        trig = (
            (bar.close > prev.high and bar.close > v)
            if long
            else (bar.close < prev.low and bar.close < v)
        )
        if not trig:
            return None
        if not self._first <= idx <= self._last:
            self._skip(token, "outside_window")
            return None
        rvol = self._rvol(token, tr, idx)
        if rvol is None or rvol < self.params.k_v:
            self._skip(token, "not_in_play")
            return None
        tr.done = True  # one proposal per instrument per day
        return self._propose(token, inst, tr, idx, bar, v, b, rvol, long, index_bar)

    def _skip(self, token: int, reason: str) -> None:
        self.skips[reason] += 1
        self.why[token] = reason

    def describe(self, token: int) -> str:
        """Why an instrument did or did not signal today (diagnostics only)."""
        if token in self.why:
            return self.why[token]
        tr = self._tracks.get(token)
        if tr is None:
            return "not_in_universe"
        if tr.peak is _State.IDLE:
            return "never_armed"  # no trend on this side of VWAP with RVOL >= k_v
        if tr.peak is _State.ARMED:
            return "no_touch"  # trended, but never pulled back to VWAP
        return "no_trigger"  # touched VWAP, but no resumption bar in time

    def _index_ok(self, index_bar: Bar | None, long: bool) -> bool | None:
        if not self.params.index_filter:
            return True
        if self._index_open is None or index_bar is None or not usable(index_bar):
            return None
        return index_bar.close > self._index_open if long else index_bar.close < self._index_open

    def _propose(
        self,
        token: int,
        inst: InstrumentDay,
        tr: _Track,
        idx: int,
        bar: Bar,
        v: float,
        b: float,
        rvol: float,
        long: bool,
        index_bar: Bar | None,
    ) -> EntryProposal | None:
        idx_ok = self._index_ok(index_bar, long)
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
        tick, t = inst.tick_paise, inst.tick
        since = [x for x in tr.bars[tr.touch_idx : idx + 1] if x is not None]
        if long:
            stop = min(min(x.low for x in since), v - b) - t
        else:
            stop = max(max(x.high for x in since), v + b) + t
        stop = round_to_tick(stop, tick, up=not long)
        ref = bar.close
        r = abs(ref - stop)
        if r <= 0:
            self._skip(token, "stop_wrong_side")
            return None
        if self.params.target == "1.5R":
            target: float = ref + 1.5 * r if long else ref - 1.5 * r
        elif self.params.target == "2R":
            target = ref + 2 * r if long else ref - 2 * r
        else:
            target = tr.session_extreme if tr.session_extreme is not None else ref
            if abs(target - ref) < r:
                self._skip(token, "extreme_under_1r")
                return None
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
            priority=rvol,
            features={
                "rvol_cum": round(rvol, 4),
                "vwap": round(v, 4),
                "band": round(b, 4),
                "touch_bar": tr.touch_idx,
                "atr": round(inst.atr, 4),
                "params": self.params.key(),
            },
        )


__all__ = [
    "FAMILY",
    "VERSION",
    "VWAP_DEFAULTS",
    "VWAP_GRID",
    "VwapParams",
    "VwapPullbackStrategy",
]
