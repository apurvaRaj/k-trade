"""Bootstrap statistics (M0 spec A3, addendum P0-06 and v2.1.1 correction).

Two-way pigeonhole bootstrap: days and instruments are drawn independently with replacement;
a trade enters a resample once for every time both its day and its instrument were drawn
(weight = day count x instrument count). Percentile interval; fixed, reported seed.
"""

from __future__ import annotations

import random
from collections import defaultdict
from collections.abc import Hashable, Sequence
from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True, slots=True)
class BootstrapResult:
    method: str
    resamples: int
    seed: int
    estimate: float
    lower: float  # 2.5th percentile (lower end of the 95% percentile interval)
    upper: float  # 97.5th percentile
    empty: int  # resamples with no trade drawn (skipped)

    def as_dict(self) -> dict[str, object]:
        return {
            "method": self.method,
            "resamples": self.resamples,
            "seed": self.seed,
            "estimate": round(self.estimate, 2),
            "lower_95": round(self.lower, 2),
            "upper_95": round(self.upper, 2),
            "empty_resamples": self.empty,
        }


def percentile(sorted_values: Sequence[float], q: float) -> float:
    """Linear-interpolation percentile of already sorted values, q in [0, 1]."""
    if not sorted_values:
        raise ValueError("no values")
    pos = q * (len(sorted_values) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(sorted_values) - 1)
    frac = pos - lo
    return sorted_values[lo] * (1 - frac) + sorted_values[hi] * frac


def pigeonhole_expectancy(
    cells: dict[tuple[int, int], tuple[float, int]],
    day_counts: Sequence[int],
    inst_counts: Sequence[int],
) -> float | None:
    """Weighted expectancy for one resample. ``cells`` maps (day_i, inst_i) to (pnl sum, n)."""
    num = den = 0.0
    for (d, i), (s, n) in cells.items():
        w = day_counts[d] * inst_counts[i]
        if w:
            num += w * s
            den += w * n
    return num / den if den else None


def pigeonhole_bootstrap(
    trades: Sequence[tuple[Hashable, Hashable, float]],
    *,
    resamples: int = 10_000,
    seed: int = 20261207,
) -> BootstrapResult:
    """``trades`` holds (day, instrument, net pnl)."""
    if not trades:
        raise ValueError("bootstrap needs at least one trade")
    days = sorted({t[0] for t in trades}, key=str)
    insts = sorted({t[1] for t in trades}, key=str)
    di = {d: k for k, d in enumerate(days)}
    ii = {x: k for k, x in enumerate(insts)}
    acc: dict[tuple[int, int], list[float]] = defaultdict(lambda: [0.0, 0])
    for d, x, p in trades:
        cell = acc[(di[d], ii[x])]
        cell[0] += p
        cell[1] += 1
    cells = {k: (v[0], int(v[1])) for k, v in acc.items()}
    rng = random.Random(seed)  # noqa: S311 - statistics, reproducible by design
    nd, ni = len(days), len(insts)
    stats: list[float] = []
    empty = 0
    for _ in range(resamples):
        dc = [0] * nd
        for _k in range(nd):
            dc[rng.randrange(nd)] += 1
        ic = [0] * ni
        for _k in range(ni):
            ic[rng.randrange(ni)] += 1
        e = pigeonhole_expectancy(cells, dc, ic)
        if e is None:
            empty += 1
            continue
        stats.append(e)
    stats.sort()
    est = sum(t[2] for t in trades) / len(trades)
    return BootstrapResult(
        "pigeonhole_day_x_instrument",
        resamples,
        seed,
        est,
        percentile(stats, 0.025),
        percentile(stats, 0.975),
        empty,
    )


def moving_block_bootstrap(
    daily_pnl: Sequence[tuple[date, float]],
    trades: int,
    *,
    block: int = 5,
    resamples: int = 10_000,
    seed: int = 20261207,
) -> BootstrapResult:
    """Sensitivity (reported, not gated): 5-day moving blocks over the daily P&L series of all
    sessions in the period (zero on days without trades); expectancy = total / trades."""
    if not daily_pnl or trades <= 0:
        raise ValueError("block bootstrap needs days and trades")
    series = [p for _, p in sorted(daily_pnl)]
    n = len(series)
    b = min(block, n)
    starts = n - b + 1
    blocks_needed = -(-n // b)
    rng = random.Random(seed)  # noqa: S311
    stats: list[float] = []
    for _ in range(resamples):
        total = 0.0
        for _k in range(blocks_needed):
            s = rng.randrange(starts)
            total += sum(series[s : s + b])
        total *= n / (blocks_needed * b)
        stats.append(total / trades)
    stats.sort()
    return BootstrapResult(
        f"moving_block_{b}d",
        resamples,
        seed,
        sum(series) / trades,
        percentile(stats, 0.025),
        percentile(stats, 0.975),
        0,
    )


__all__ = [
    "BootstrapResult",
    "moving_block_bootstrap",
    "percentile",
    "pigeonhole_bootstrap",
    "pigeonhole_expectancy",
]
