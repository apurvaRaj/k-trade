"""Day-end movers report: each day's biggest gainers and losers, and what stopped each one.

Diagnostics only (no rule reads it, nothing is traded). For one session it ranks every
instrument with data by its close against the previous close, then, for the top movers each
way, gives the universe verdict (spec 3.1 exclusion reason), the ORB and VWAP pullback
verdicts at the default parameters (spec 4 and 5), and, where a strategy proposed an entry,
the sizing verdict (cost floor, width cap). Position and daily limits are not applied, so a
"signal" here may still have been refused by the day's risk state.

It answers "why didn't the bot trade X?" with the same code the backtest and the engine use.
Picking movers after the close is hindsight; the report also shows how much of each move was
already done when ORB's opening range closed.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime

from algot.backtest.dataset import Dataset
from algot.backtest.runner import DayBars, RunSpec
from algot.backtest.universe import UniverseBuilder
from algot.clock import IST
from algot.domain.types import EntryProposal, Side
from algot.risk.costs import Bucket, CostModel
from algot.risk.sizing import size_entry
from algot.strategy.base import SESSION_BARS, bar_index, index_time
from algot.strategy.orb import ORB_DEFAULTS, OrbStrategy
from algot.strategy.vwap_pullback import VWAP_DEFAULTS, VwapPullbackStrategy

OR_END_IDX = ORB_DEFAULTS.n  # first bar after the default opening range (09:30)
MIN_MOVE_FOR_SHARE = 0.005  # below 0.5% the "done by 09:30" share is noise


@dataclass(frozen=True, slots=True)
class MoverRow:
    day: date
    kind: str  # gainer | loser
    rank: int
    token: int
    symbol: str
    change: float  # close / previous close - 1
    gap: float  # open / previous close - 1
    done_at_or_end: float | None  # share of the day's move already done at 09:30
    universe: str  # "member" or the exclusion reason
    orb: str
    vwap: str

    def as_csv_row(self) -> dict[str, object]:
        d = asdict(self)
        d["change"] = round(self.change, 6)
        d["gap"] = round(self.gap, 6)
        d["done_at_or_end"] = None if self.done_at_or_end is None else round(self.done_at_or_end, 4)
        return d


@dataclass(frozen=True, slots=True)
class _Verdict:
    side: Side
    text: str


def _sizing_text(p: EntryProposal, member_atr: float, bucket: Bucket, tick: float) -> str:
    spec = RunSpec(start=date.min, end=date.max)
    s = size_entry(
        ref_price=p.ref_price,
        stop=p.stop_trigger,
        atr=member_atr,
        bucket=bucket,
        tick=tick,
        limits=spec.sizing,
        model=CostModel(),
    )
    at = p.signal_ts.astimezone(IST).strftime("%H:%M")
    r_pct = abs(p.ref_price - p.stop_trigger) / p.ref_price
    what = "signal" if s.approved else f"refused ({s.reason})"
    return f"{what} {p.side.value} {at}, stop {r_pct:.2%}"


def movers_report(dataset: Dataset, day: date, top: int = 10) -> list[MoverRow]:
    """Top ``top`` gainers and losers of ``day`` and why each was or was not traded."""
    if day not in dataset.calendar():
        raise ValueError(f"{day} is not a session in the dataset")
    uni = UniverseBuilder(dataset).build(day)
    meta = dataset.instruments()
    tokens = [t for t in meta if t != dataset.index_token]

    # Strategies at the frozen defaults, run over the members' bars exactly as the runner does.
    strategies: list[OrbStrategy | VwapPullbackStrategy] = [
        OrbStrategy(Side.LONG, ORB_DEFAULTS),
        OrbStrategy(Side.SHORT, ORB_DEFAULTS),
        VwapPullbackStrategy(Side.LONG, VWAP_DEFAULTS),
        VwapPullbackStrategy(Side.SHORT, VWAP_DEFAULTS),
    ]
    ctx = {t: m.ctx for t, m in uni.members.items()}
    for s in strategies:
        s.start_day(day, ctx)
    bars = DayBars.load(dataset, day, uni.members)
    proposals: dict[tuple[str, Side, int], EntryProposal] = {}
    for idx in range(SESSION_BARS):
        ts = datetime.combine(day, index_time(idx), tzinfo=IST)
        for s in strategies:
            for p in s.on_bar_close(ts, bars.by_idx[idx], bars.index_bars.get(idx)):
                proposals.setdefault((p.family, p.side, p.token), p)

    def verdict(family_strats: Sequence[OrbStrategy | VwapPullbackStrategy], token: int) -> str:
        if token not in uni.members:
            return "-"
        m = uni.members[token]
        out: list[_Verdict] = []
        for s in family_strats:
            p = proposals.get((s.family, s.side, token))
            if p is not None:
                out.append(_Verdict(s.side, _sizing_text(p, m.ctx.atr, m.bucket, m.ctx.tick)))
        if out:
            return "; ".join(v.text for v in out)
        reasons = {s.side: s.describe(token) for s in family_strats}
        if len(set(reasons.values())) == 1:
            return next(iter(reasons.values()))
        # ORB: one side says "other_direction"; report the side the opening range chose.
        useful = {k: v for k, v in reasons.items() if v != "other_direction"}
        return "; ".join(f"{k.value}: {v}" for k, v in sorted(useful.items()))

    orb = [s for s in strategies if isinstance(s, OrbStrategy)]
    vwap = [s for s in strategies if isinstance(s, VwapPullbackStrategy)]

    moves: list[tuple[float, int, float, float | None]] = []
    for t in tokens:
        today = dataset.minute_bars(t, day)
        daily = [b for b in dataset.daily(t) if b.day < day]
        if not today or not daily:
            continue
        prev = daily[-1].close
        if prev <= 0:
            continue
        change = today[-1].close / prev - 1
        gap = today[0].open / prev - 1
        at_or = [b for b in today if bar_index(b.ts) < OR_END_IDX]
        done = None
        if at_or and abs(change) >= MIN_MOVE_FOR_SHARE:
            done = (at_or[-1].close / prev - 1) / change
        moves.append((change, t, gap, done))

    rows: list[MoverRow] = []
    for kind, ordered in (
        ("gainer", sorted(moves, key=lambda m: (-m[0], m[1]))),
        ("loser", sorted(moves, key=lambda m: (m[0], m[1]))),
    ):
        for rank, (change, t, gap, done) in enumerate(ordered[:top], 1):
            if (kind == "gainer" and change <= 0) or (kind == "loser" and change >= 0):
                break
            rows.append(
                MoverRow(
                    day=day,
                    kind=kind,
                    rank=rank,
                    token=t,
                    symbol=meta[t].symbol,
                    change=change,
                    gap=gap,
                    done_at_or_end=done,
                    universe="member"
                    if t in uni.members
                    else uni.excluded_by_token.get(t, "no_data"),
                    orb=verdict(orb, t),
                    vwap=verdict(vwap, t),
                )
            )
    return rows


def rows_csv(rows: Sequence[MoverRow]) -> str:
    buf = io.StringIO()
    fields = list(MoverRow.__dataclass_fields__)
    w = csv.DictWriter(buf, fieldnames=fields, lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow(r.as_csv_row())
    return buf.getvalue()


def rows_markdown(rows: Sequence[MoverRow], day: date) -> str:
    def pct(x: float | None) -> str:
        return "" if x is None else f"{x:+.1%}"

    lines = [
        f"# Movers report, {day}",
        "",
        "Diagnostics only. Default parameters; daily position and loss limits not applied. "
        "Picking movers after the close is hindsight: 'done by 09:30' is the share of the "
        "day's move already made when ORB's opening range closed.",
        "",
    ]
    for kind in ("gainer", "loser"):
        lines += [
            f"## Top {kind}s",
            "",
            "| # | Stock | Change | Gap | Done by 09:30 | Universe | ORB | VWAP pullback |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for r in rows:
            if r.kind != kind:
                continue
            done = "" if r.done_at_or_end is None else f"{r.done_at_or_end:.0%}"
            lines.append(
                f"| {r.rank} | {r.symbol} | {pct(r.change)} | {pct(r.gap)} | {done} | "
                f"{r.universe} | {r.orb} | {r.vwap} |"
            )
        lines.append("")
    return "\n".join(lines)


__all__ = ["MoverRow", "movers_report", "rows_csv", "rows_markdown"]
