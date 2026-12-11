"""Trade-list metrics (M0 spec section 10). Net rupees per completed trade throughout."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from algot.backtest.runner import Trade


@dataclass(frozen=True, slots=True)
class Summary:
    trades: int
    net: float
    expectancy: float
    profit_factor: float  # inf when there are no losing trades and some profit
    win_rate: float
    avg_r: float
    max_drawdown: float
    days: int
    instruments: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "trades": self.trades,
            "net": round(self.net, 2),
            "expectancy": round(self.expectancy, 2),
            "profit_factor": _round_pf(self.profit_factor),
            "win_rate": round(self.win_rate, 4),
            "avg_r": round(self.avg_r, 4),
            "max_drawdown": round(self.max_drawdown, 2),
            "days": self.days,
            "instruments": self.instruments,
        }


def _round_pf(pf: float) -> float | str:
    return "inf" if pf == float("inf") else round(pf, 4)


def ordered(trades: Iterable[Trade]) -> list[Trade]:
    return sorted(trades, key=lambda t: (t.exit_ts, t.entry_ts, t.token, t.family, t.side.value))


def profit_factor(pnls: Iterable[float]) -> float:
    wins = losses = 0.0
    for p in pnls:
        if p > 0:
            wins += p
        elif p < 0:
            losses -= p
    if losses == 0:
        return float("inf") if wins > 0 else 0.0
    return wins / losses


def max_drawdown(pnls: Sequence[float]) -> float:
    """Largest peak-to-trough fall of the cumulative P&L curve (starting at 0)."""
    peak = equity = 0.0
    worst = 0.0
    for p in pnls:
        equity += p
        peak = max(peak, equity)
        worst = max(worst, peak - equity)
    return worst


def worst_cumulative_loss(pnls: Sequence[float]) -> float:
    """Worst loss from any start date to any later date (against the venture stop)."""
    return max_drawdown(pnls)


def summarise(trades: Sequence[Trade]) -> Summary:
    ts = ordered(trades)
    pnls = [t.net_pnl for t in ts]
    n = len(ts)
    net = sum(pnls)
    return Summary(
        trades=n,
        net=net,
        expectancy=net / n if n else 0.0,
        profit_factor=profit_factor(pnls),
        win_rate=sum(1 for p in pnls if p > 0) / n if n else 0.0,
        avg_r=sum(t.r_multiple for t in ts) / n if n else 0.0,
        max_drawdown=max_drawdown(pnls),
        days=len({t.day for t in ts}),
        instruments=len({t.token for t in ts}),
    )


def group_by(trades: Sequence[Trade], key: Callable[[Trade], object]) -> dict[str, Summary]:
    groups: dict[str, list[Trade]] = defaultdict(list)
    for t in trades:
        groups[str(key(t))].append(t)
    return {k: summarise(v) for k, v in sorted(groups.items())}


def monthly_net(trades: Sequence[Trade]) -> dict[str, float]:
    out: dict[str, float] = defaultdict(float)
    for t in trades:
        out[t.day.strftime("%Y-%m")] += t.net_pnl
    return {k: round(v, 2) for k, v in sorted(out.items())}


def mean_monthly_net(trades: Sequence[Trade], months: int) -> float:
    """Mean net P&L per calendar month over ``months`` months (months without trades count)."""
    if months <= 0:
        return 0.0
    return sum(t.net_pnl for t in trades) / months


def concentration(trades: Sequence[Trade]) -> tuple[str | None, float]:
    """Largest single-instrument share of net profit (spec A7). 1.0+ means one name is
    responsible for at least all of it; returned as (symbol, share)."""
    total = sum(t.net_pnl for t in trades)
    by: dict[str, float] = defaultdict(float)
    for t in trades:
        by[t.symbol] += t.net_pnl
    if not by:
        return None, 0.0
    sym, best = max(by.items(), key=lambda kv: (kv[1], kv[0]))
    if total <= 0:
        return sym, float("inf") if best > 0 else 0.0
    return sym, best / total


def longest_losing_streak(trades: Sequence[Trade]) -> int:
    best = cur = 0
    for t in ordered(trades):
        cur = cur + 1 if t.net_pnl < 0 else 0
        best = max(best, cur)
    return best


def worst_days(trades: Sequence[Trade], n: int = 5) -> list[tuple[date, float]]:
    by: dict[date, float] = defaultdict(float)
    for t in trades:
        by[t.day] += t.net_pnl
    return sorted(((d, round(v, 2)) for d, v in by.items()), key=lambda x: (x[1], x[0]))[:n]


def entry_hour(t: Trade) -> str:
    return t.entry_ts.strftime("%H:00")


def gap_bucket(gap: float) -> str:
    a = abs(gap)
    if a < 0.01:
        return "<1%"
    if a < 0.03:
        return "1-3%"
    return ">=3%"


__all__ = [
    "Summary",
    "concentration",
    "entry_hour",
    "gap_bucket",
    "group_by",
    "longest_losing_streak",
    "max_drawdown",
    "mean_monthly_net",
    "monthly_net",
    "ordered",
    "profit_factor",
    "summarise",
    "worst_cumulative_loss",
    "worst_days",
]
