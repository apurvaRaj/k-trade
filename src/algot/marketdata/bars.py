"""Tick-to-1-minute bar builder (architecture v2.1 "Bar building and repair", addendum P1-02).

Pure and deterministic: no I/O and no wall clock. The caller feeds ticks, feed connection
events and the current time; the builder returns closed bars.

Rules:

- A bar covers [t, t + 60 s) of *exchange* time and is labelled by t. Only the continuous
  session [open, close) forms bars; pre-open ticks only set the volume baseline.
- Bar volume is the cumulative day volume at the bar's last tick minus the last cumulative
  volume seen before the bar started (the baseline). The baseline carries across bars and
  reconnects and resets only at the start of the day.
- Volume that cannot be placed in a minute (traded during a feed gap, before the first
  observation, in minutes without ticks, or carried by a tick that arrived after its bar
  closed) goes to ``unattributed_volume`` on the next bar, which is flagged. It is never
  presented as that minute's volume. So for every instrument and day:
  sum(volume + unattributed_volume) + unplaced = last cumulative - first baseline,
  except across a cumulative reset; for an unbroken, monotonic sequence starting at the first
  observation, unattributed is zero and the bar volumes alone add up.
- 09:15 baseline: the pre-open matched volume when a pre-open tick was seen; otherwise the
  baseline is 0 and the first bar is flagged PREOPEN_UNKNOWN (its volume includes pre-open).
- A fall in cumulative volume is a reset: the bar is flagged, the baseline moves to the new
  value, and the reset count is reported so the caller can alert on repeats.
- A tick older than the last accepted one is out of order and ignored. An exact repeat of the
  last tick is a duplicate and ignored.
- A bar closes ``close_delay`` after its end. A tick for a closed minute is late: it never
  changes the closed bar; any volume it adds becomes unattributed on the next bar.
- Minutes with no ticks while the feed stayed connected, where the next tick shows the
  cumulative volume unchanged, are emitted as synthetic zero-volume bars flagged NO_TRADE |
  SYNTHETIC: that is the direct evidence the completeness report needs (addendum P1-07).
  If the cumulative volume moved, those minutes get no bar and stay unresolved.
- Any bar whose minute overlaps a feed gap (disconnect to reconnect) is flagged INCOMPLETE.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from enum import IntFlag

MINUTE = timedelta(minutes=1)


class BarFlag(IntFlag):
    """Bits stored in candles_1m.quality_flags. Never renumber: values are persisted."""

    NONE = 0
    INCOMPLETE = 1  # minute overlaps a feed gap; strategies skip it
    UNATTRIBUTED = 2  # carries volume that belongs to earlier, unknown minutes
    VOLUME_RESET = 4  # cumulative volume fell inside this bar
    PREOPEN_UNKNOWN = 8  # first bar of the day; pre-open volume could not be separated
    LATE_TICK = 16  # a tick for an already closed bar added volume carried here
    NO_TRADE = 32  # verified no trade in this minute
    SYNTHETIC = 64  # no tick in this minute; bar made from the evidence of the next tick
    EXCLUDED = 128  # failed validation; never used for research or signals


# A bar with any of these flags is not usable as a signal bar (M0 spec, data hygiene).
UNUSABLE = (
    BarFlag.INCOMPLETE
    | BarFlag.UNATTRIBUTED
    | BarFlag.VOLUME_RESET
    | BarFlag.PREOPEN_UNKNOWN
    | BarFlag.LATE_TICK
    | BarFlag.EXCLUDED
)


def flag_names(flags: int) -> str | None:
    names = [f.name for f in BarFlag if f and f.name and flags & f]
    return ",".join(names) if names else None


@dataclass(frozen=True, slots=True)
class Tick:
    instrument_token: int
    exchange_ts: datetime
    last_price: Decimal
    cumulative_volume: int


@dataclass(frozen=True, slots=True)
class Bar:
    instrument_token: int
    ts: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    unattributed_volume: int
    flags: BarFlag
    tick_count: int

    @property
    def reason(self) -> str | None:
        return flag_names(self.flags & ~BarFlag.NO_TRADE)


@dataclass(slots=True)
class TokenStats:
    resets: int = 0
    late_ticks: int = 0
    out_of_order: int = 0
    duplicates: int = 0
    outside_session: int = 0
    unplaced_volume: int = 0  # unattributed volume left with no following bar at day end
    preopen_volume: int | None = None  # cumulative volume at the last pre-open tick


@dataclass(slots=True)
class _OpenBar:
    ts: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int = 0
    unattributed: int = 0
    flags: BarFlag = BarFlag.NONE
    ticks: int = 0


@dataclass(slots=True)
class _State:
    last_ts: datetime | None = None
    last_cum: int | None = None
    last_price: Decimal | None = None
    last_minute: datetime | None = None  # minute of the last accepted tick
    pending_unattributed: int = 0
    pending_flags: BarFlag = BarFlag.NONE
    bar: _OpenBar | None = None
    stats: TokenStats = field(default_factory=TokenStats)


def floor_minute(ts: datetime) -> datetime:
    return ts.replace(second=0, microsecond=0)


class BarBuilder:
    """Builds bars for many instruments over one trading session."""

    def __init__(
        self,
        session_open: datetime,
        session_close: datetime,
        *,
        close_delay: timedelta = timedelta(seconds=2),
    ) -> None:
        if session_open.tzinfo is None or session_close.tzinfo is None:
            raise ValueError("session times must be timezone-aware")
        if floor_minute(session_open) != session_open or session_close <= session_open:
            raise ValueError("session must open on a minute boundary and close after it opens")
        self.session_open = session_open
        self.session_close = session_close
        self.close_delay = close_delay
        self._states: dict[int, _State] = {}
        self._gaps: list[tuple[datetime, datetime | None]] = []
        self._closed_through: datetime | None = None  # last minute known to be closed

    # ------------------------------------------------------------ feed connection

    def on_disconnect(self, at: datetime) -> None:
        if self._gaps and self._gaps[-1][1] is None:
            return
        self._gaps.append((at, None))

    def on_reconnect(self, at: datetime) -> None:
        if self._gaps and self._gaps[-1][1] is None:
            start, _ = self._gaps[-1]
            self._gaps[-1] = (start, max(at, start))

    @property
    def closed_through(self) -> datetime | None:
        """The last minute whose bars are all closed (its end plus the close delay passed).

        A bar for an earlier minute can still come out of ``on_tick`` (a synthetic no-trade
        bar), but no ordinary bar for a minute at or before this one is open any more."""
        return self._closed_through

    @property
    def gaps(self) -> list[tuple[datetime, datetime | None]]:
        return list(self._gaps)

    def _gap_overlaps(self, start: datetime, end: datetime) -> bool:
        """True if any feed gap overlaps the half-open interval [start, end)."""
        for g_start, g_end in self._gaps:
            if g_start < end and (g_end is None or g_end > start):
                return True
        return False

    # ------------------------------------------------------------ ticks

    def stats(self, token: int) -> TokenStats:
        return self._state(token).stats

    def all_stats(self) -> dict[int, TokenStats]:
        return {token: st.stats for token, st in sorted(self._states.items())}

    def _state(self, token: int) -> _State:
        state = self._states.get(token)
        if state is None:
            state = self._states[token] = _State()
        return state

    def on_tick(self, tick: Tick) -> list[Bar]:
        """Apply one tick. Returns bars closed by it (earlier bars and synthetic no-trade bars)."""
        st = self._state(tick.instrument_token)
        ts, cum, price = tick.exchange_ts, tick.cumulative_volume, tick.last_price
        if ts.tzinfo is None:
            raise ValueError("tick exchange_ts must be timezone-aware")

        if ts >= self.session_close:
            st.stats.outside_session += 1
            return []
        if st.last_ts is not None:
            if ts < st.last_ts:
                st.stats.out_of_order += 1
                return []
            if ts == st.last_ts and cum == st.last_cum and price == st.last_price:
                st.stats.duplicates += 1
                return []

        if ts < self.session_open:  # pre-open: baseline only
            if st.last_cum is not None and cum < st.last_cum:
                st.stats.resets += 1
            st.last_ts, st.last_cum, st.last_price = ts, cum, price
            st.last_minute = self.session_open - MINUTE
            st.stats.preopen_volume = cum
            return []

        minute = floor_minute(ts)
        if self._closed_through is not None and minute <= self._closed_through:
            return self._late_tick(st, tick)

        out: list[Bar] = []
        if st.bar is not None and st.bar.ts < minute:
            out.append(self._finalize(tick.instrument_token, st))

        new_bar = st.bar is None
        if new_bar:
            st.bar = _OpenBar(ts=minute, open=price, high=price, low=price, close=price)
            st.bar.unattributed = st.pending_unattributed
            st.bar.flags |= st.pending_flags
            st.pending_unattributed, st.pending_flags = 0, BarFlag.NONE
        bar = st.bar
        if bar is None:  # pragma: no cover - set just above
            raise RuntimeError("no open bar")

        if st.last_cum is None:
            # First observation of the day.
            if minute == self.session_open:
                bar.volume += cum
                bar.flags |= BarFlag.PREOPEN_UNKNOWN
            else:
                bar.unattributed += cum
                bar.flags |= BarFlag.UNATTRIBUTED
        elif cum < st.last_cum:
            st.stats.resets += 1
            bar.flags |= BarFlag.VOLUME_RESET
            # The baseline moves to the new value; volume before the reset stays counted.
        else:
            delta = cum - st.last_cum
            if new_bar:
                out.extend(self._open_after(tick.instrument_token, st, minute, delta))
            else:
                bar.volume += delta

        bar.high = max(bar.high, price)
        bar.low = min(bar.low, price)
        bar.close = price
        bar.ticks += 1
        st.last_ts, st.last_cum, st.last_price, st.last_minute = ts, cum, price, minute
        return out

    def _open_after(self, token: int, st: _State, minute: datetime, delta: int) -> list[Bar]:
        """Attribute ``delta`` at the first tick of a new bar, given what came before it."""
        bar = st.bar
        if bar is None or st.last_minute is None or st.last_ts is None:  # pragma: no cover
            raise RuntimeError("bar state missing")
        skipped_start = st.last_minute + MINUTE
        feed_gap = self._gap_overlaps(st.last_ts, minute + MINUTE)
        if skipped_start == minute and not feed_gap:
            bar.volume += delta  # adjacent minute, feed connected: the normal case
            return []
        if delta == 0 and not feed_gap:
            # Connected throughout and nothing traded: verified no-trade minutes.
            return self._no_trade_bars(token, st, skipped_start, minute)
        bar.unattributed += delta
        if delta:
            bar.flags |= BarFlag.UNATTRIBUTED
        return []

    def _no_trade_bars(self, token: int, st: _State, start: datetime, end: datetime) -> list[Bar]:
        price = st.last_price
        if price is None:  # pragma: no cover - a tick was seen before
            raise RuntimeError("no last price")
        bars = []
        m = max(start, self.session_open)
        while m < end:
            bars.append(
                Bar(
                    instrument_token=token,
                    ts=m,
                    open=price,
                    high=price,
                    low=price,
                    close=price,
                    volume=0,
                    unattributed_volume=0,
                    flags=BarFlag.NO_TRADE | BarFlag.SYNTHETIC,
                    tick_count=0,
                )
            )
            m += MINUTE
        return bars

    def _late_tick(self, st: _State, tick: Tick) -> list[Bar]:
        st.stats.late_ticks += 1
        cum = tick.cumulative_volume
        added = cum if st.last_cum is None else cum - st.last_cum
        if added > 0:
            st.pending_unattributed += added
            st.pending_flags |= BarFlag.LATE_TICK | BarFlag.UNATTRIBUTED
        if st.last_cum is None or cum > st.last_cum:
            st.last_cum = cum
        minute = floor_minute(tick.exchange_ts)
        if st.last_minute is None or minute > st.last_minute:
            st.last_minute = minute
        st.last_ts, st.last_price = tick.exchange_ts, tick.last_price
        return []

    # ------------------------------------------------------------ time

    def on_time(self, now: datetime) -> list[Bar]:
        """Close every bar whose end plus the close delay has passed."""
        cutoff = floor_minute(now - self.close_delay) - MINUTE
        if now - self.close_delay >= self.session_close:
            cutoff = self.session_close - MINUTE
        out = []
        if self._closed_through is None or cutoff > self._closed_through:
            self._closed_through = cutoff
            for token, st in sorted(self._states.items()):
                if st.bar is not None and st.bar.ts <= cutoff:
                    out.append(self._finalize(token, st))
        if cutoff >= self.session_close - MINUTE:
            for st in self._states.values():
                st.stats.unplaced_volume += st.pending_unattributed
                st.pending_unattributed = 0
        return out

    def _finalize(self, token: int, st: _State) -> Bar:
        b = st.bar
        if b is None:  # pragma: no cover - callers check
            raise RuntimeError("no open bar")
        st.bar = None
        flags = b.flags
        if self._gap_overlaps(b.ts, b.ts + MINUTE):
            flags |= BarFlag.INCOMPLETE
        if b.unattributed:
            flags |= BarFlag.UNATTRIBUTED
        if b.volume == 0 and b.unattributed == 0 and not flags & UNUSABLE:
            flags |= BarFlag.NO_TRADE
        return Bar(
            instrument_token=token,
            ts=b.ts,
            open=b.open,
            high=b.high,
            low=b.low,
            close=b.close,
            volume=b.volume,
            unattributed_volume=b.unattributed,
            flags=flags,
            tick_count=b.ticks,
        )
