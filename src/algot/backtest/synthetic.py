"""Deterministic synthetic market for tests, golden runs and a demo without broker data.

Not a market model: it only has to exercise every code path (stocks in play, trends and
pullbacks, gaps, missing and flagged bars, F&O ban days, band locks) reproducibly.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from algot.backtest.dataset import DayEvidence, InstrumentMeta, MemoryDataset
from algot.clock import IST
from algot.domain.ticks import round_to_tick
from algot.domain.types import Bar, DailyBar
from algot.strategy.base import SESSION_BARS, index_time

INDEX_TOKEN = 256265  # Nifty 50 on Kite


@dataclass(frozen=True, slots=True)
class SyntheticConfig:
    seed: int = 7
    start: date = date(2025, 1, 6)
    days: int = 60
    instruments: int = 8
    in_play_prob: float = 0.25
    missing_bar_prob: float = 0.0002
    flagged_bar_prob: float = 0.00002


def weekdays(start: date, n: int) -> list[date]:
    out: list[date] = []
    d = start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _volume_profile() -> list[float]:
    # U-shape: heavy open and close, quiet midday; normalised to sum 1.
    raw = [1.0 + 3.0 * ((i - 187) / 187) ** 2 for i in range(SESSION_BARS)]
    total = sum(raw)
    return [r / total for r in raw]


def _day_bars(
    rng: random.Random,
    day: date,
    open_price: float,
    drift: float,
    vol: float,
    day_volume: float,
    tick_paise: int,
    profile: list[float],
    *,
    missing_p: float,
    flagged_p: float,
    pullback: bool,
) -> list[Bar]:
    bars: list[Bar] = []
    price = open_price
    for i in range(SESSION_BARS):
        mu = drift
        if pullback and 60 <= i < 75:
            mu = -2.5 * drift  # pull back towards VWAP, then resume
        o = price
        c = max(o * (1 + mu + rng.gauss(0, vol)), 1.0)
        hi = max(o, c) * (1 + abs(rng.gauss(0, vol / 2)))
        lo = min(o, c) * (1 - abs(rng.gauss(0, vol / 2)))
        o_, c_ = (round_to_tick(x, tick_paise, up=False) for x in (o, c))
        hi_ = round_to_tick(hi, tick_paise, up=True)
        lo_ = round_to_tick(lo, tick_paise, up=False)
        hi_, lo_ = max(hi_, o_, c_), min(lo_, o_, c_)
        v = max(int(day_volume * profile[i] * rng.uniform(0.6, 1.4)), 0)
        price = c
        if rng.random() < missing_p:
            continue
        flags = 1 if rng.random() < flagged_p else 0
        ts = datetime.combine(day, index_time(i), tzinfo=IST)
        bars.append(Bar(ts, o_, hi_, lo_, c_, v, flags))
    return bars


def _daily(day: date, bars: list[Bar]) -> DailyBar:
    return DailyBar(
        day,
        bars[0].open,
        max(b.high for b in bars),
        min(b.low for b in bars),
        bars[-1].close,
        sum(b.volume for b in bars),
    )


def make_dataset(cfg: SyntheticConfig | None = None) -> MemoryDataset:
    cfg = cfg or SyntheticConfig()
    rng = random.Random(cfg.seed)  # noqa: S311 - reproducible test data, not security
    days = weekdays(cfg.start, cfg.days)
    profile = _volume_profile()
    meta = {INDEX_TOKEN: InstrumentMeta(INDEX_TOKEN, "NIFTY 50", 5, "verified")}
    ds = MemoryDataset(
        name=f"synthetic-seed{cfg.seed}-d{cfg.days}-n{cfg.instruments}",
        index_token=INDEX_TOKEN,
        session_days=days,
        meta=meta,
    )
    # Index: mild daily trend, no volume.
    level = 24_000.0
    index_dir: dict[date, float] = {}
    for d in days:
        drift = rng.choice((-1, 1)) * rng.uniform(0.00002, 0.00008)
        index_dir[d] = drift
        bars = _day_bars(
            rng, d, level, drift, 0.0003, 0, 5, profile, missing_p=0, flagged_p=0, pullback=False
        )
        bars = [Bar(b.ts, b.open, b.high, b.low, b.close, 0, 0) for b in bars]
        ds.minutes[(INDEX_TOKEN, d)] = bars
        ds.daily_bars.setdefault(INDEX_TOKEN, []).append(_daily(d, bars))
        level = bars[-1].close
    for n in range(cfg.instruments):
        token = 1_000 + n
        tick = 5 if n % 3 else 10
        meta[token] = InstrumentMeta(token, f"SYN{n:02d}", tick, "estimated")
        price = rng.uniform(300, 3_000)
        base_value = rng.choice((60, 150, 700)) * 10_000_000  # MDTV buckets C, B, A
        for i, d in enumerate(days):
            gap = rng.gauss(0, 0.006)
            in_play = rng.random() < cfg.in_play_prob
            direction = 1 if index_dir[d] > 0 else -1
            if rng.random() < 0.3:
                direction = -direction
            drift = direction * (0.00008 if in_play else rng.uniform(0, 0.00004))
            volume = base_value / price * (3.5 if in_play else rng.uniform(0.8, 1.2))
            if in_play:
                gap += direction * 0.01
            bars = _day_bars(
                rng,
                d,
                price * (1 + gap),
                drift,
                0.0016 if in_play else 0.001,
                volume,
                tick,
                profile,
                missing_p=cfg.missing_bar_prob,
                flagged_p=cfg.flagged_bar_prob,
                pullback=in_play and rng.random() < 0.6,
            )
            ds.minutes[(token, d)] = bars
            ds.daily_bars.setdefault(token, []).append(_daily(d, bars))
            price = bars[-1].close
            prev = ds.daily_bars[token][-2].close if i else bars[0].open
            # The last instrument has partial evidence (estimated labels); the others full.
            full = n != cfg.instruments - 1
            ds.evidence_map[(token, d)] = DayEvidence(
                fo_member=full or i % 2 == 0,
                fo_ban=(n == 1 and i % 17 == 5),
                surveillance=False if full else None,
                band_low=round(prev * 0.8, 2) if full else None,
                band_high=round(prev * 1.2, 2) if full else None,
                locked_prev_close=False if full else None,
                nifty500=True,
            )
    return ds


__all__ = ["INDEX_TOKEN", "SyntheticConfig", "make_dataset", "weekdays"]
