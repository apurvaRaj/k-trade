"""Research report: trade list CSV, JSON summary and a Markdown report (M0 spec section 10)."""

from __future__ import annotations

import csv
import hashlib
import io
import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from algot.backtest.acceptance import GateResult, verified
from algot.backtest.bootstrap import moving_block_bootstrap
from algot.backtest.metrics import (
    entry_hour,
    gap_bucket,
    group_by,
    longest_losing_streak,
    monthly_net,
    ordered,
    summarise,
    worst_cumulative_loss,
    worst_days,
)
from algot.backtest.runner import Trade
from algot.backtest.walkforward import WalkForward
from algot.risk.costs import CHARGE_MODEL_VERSION
from algot.strategy.base import SPEC_VERSION

TRADE_FIELDS = (
    "family",
    "side",
    "symbol",
    "token",
    "day",
    "signal_ts",
    "entry_ts",
    "exit_ts",
    "qty",
    "entry_price",
    "exit_price",
    "ref_price",
    "stop",
    "risk_per_share",
    "gross_pnl",
    "charges",
    "net_pnl",
    "r_multiple",
    "exit_reason",
    "bucket",
    "verified",
    "labels",
    "priority",
    "gap",
    "params",
)

VENTURE_STOP = 25_000.0
TUESDAY_EXPIRY_FROM = date(2025, 9, 1)  # NSE moved monthly stock expiries to Tuesday


def trades_csv(trades: Sequence[Trade]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(TRADE_FIELDS)
    for t in ordered(trades):
        w.writerow(
            [
                t.family,
                t.side.value,
                t.symbol,
                t.token,
                t.day.isoformat(),
                t.signal_ts.isoformat(),
                t.entry_ts.isoformat(),
                t.exit_ts.isoformat(),
                t.qty,
                f"{t.entry_price:.4f}",
                f"{t.exit_price:.4f}",
                f"{t.ref_price:.4f}",
                f"{t.stop:.4f}",
                f"{t.risk_per_share:.4f}",
                f"{t.gross_pnl:.2f}",
                f"{t.charges:.2f}",
                f"{t.net_pnl:.2f}",
                f"{t.r_multiple:.4f}",
                t.exit_reason.value,
                t.bucket,
                int(t.verified),
                t.labels,
                f"{t.priority:.4f}",
                "" if t.gap is None else f"{t.gap:.6f}",
                t.params,
            ]
        )
    return buf.getvalue()


def trades_hash(trades: Sequence[Trade]) -> str:
    """SHA-256 of the canonical trade list: the golden-test and determinism fingerprint."""
    return hashlib.sha256(trades_csv(trades).encode()).hexdigest()


def monthly_expiry(year: int, month: int, sessions: set[date]) -> date:
    """Monthly stock-derivative expiry: last Thursday (last Tuesday from Sep 2025), moved to
    the previous trading day on a holiday. Rule-based; check against NSE for old dates."""
    weekday = 1 if date(year, month, 1) >= TUESDAY_EXPIRY_FROM else 3
    d = date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)
    while d.weekday() != weekday:
        d -= timedelta(days=1)
    while sessions and d not in sessions:
        d -= timedelta(days=1)
    return d


@dataclass
class ReportInputs:
    wf: WalkForward
    gate: GateResult
    run_meta: dict[str, Any]
    scenarios: Mapping[str, Sequence[Trade]] = field(default_factory=dict)  # name -> OOS trades
    benchmark: Sequence[Trade] | None = None
    no_index_filter: Sequence[Trade] | None = None
    robustness: dict[str, float] | None = None
    skips: Counter[str] = field(default_factory=Counter)
    excluded: Counter[str] = field(default_factory=Counter)
    sessions: Sequence[date] = ()
    completeness_md: str | None = None


def _table(headers: Sequence[str], rows: Sequence[Sequence[object]]) -> str:
    out = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def _summary_rows(groups: dict[str, Any]) -> list[list[object]]:
    rows = []
    for k, s in groups.items():
        d = s.as_dict()
        rows.append([k, d["trades"], d["net"], d["expectancy"], d["profit_factor"], d["win_rate"]])
    return rows


def build_report(inp: ReportInputs) -> tuple[str, dict[str, Any]]:
    wf, gate = inp.wf, inp.gate
    oos = gate.verified_oos
    s = summarise(oos)
    sessions = set(inp.sessions)
    expiries = {monthly_expiry(d.year, d.month, sessions) for d in sessions} if sessions else set()
    daily: dict[date, float] = dict.fromkeys(
        [d for d in inp.sessions if any(w.test_start <= d <= w.test_end for w in wf.plan.windows)],
        0.0,
    )
    for t in oos:
        daily[t.day] = daily.get(t.day, 0.0) + t.net_pnl
    block = (
        moving_block_bootstrap(sorted(daily.items()), len(oos), seed=gate.bootstrap.seed)
        if oos and daily and gate.bootstrap
        else None
    )
    data: dict[str, Any] = {
        "meta": {
            **inp.run_meta,
            "spec_version": SPEC_VERSION,
            "charge_model": CHARGE_MODEL_VERSION,
            "family": wf.family.name,
            "status": gate.status,
            "searches": wf.searches,
        },
        "plan": {
            "first": wf.plan.first.isoformat(),
            "d_end": wf.plan.d_end.isoformat(),
            "holdout_start": wf.plan.holdout_start.isoformat(),
            "test_months": wf.plan.test_months,
            "windows": len(wf.plan.windows),
            "can_gate": wf.plan.can_gate,
            "note": wf.plan.note,
        },
        "criteria": [
            {"id": c.id, "name": c.name, "verdict": c.verdict.value, "value": c.value}
            for c in gate.criteria
        ],
        "oos": s.as_dict(),
        "bootstrap": gate.bootstrap.as_dict() if gate.bootstrap else None,
        "block_bootstrap": block.as_dict() if block else None,
        "sides": {},
        "final_params": {},
        "trades_sha256": trades_hash(oos),
    }
    for side, sr in wf.sides.items():
        data["sides"][side.value] = {
            "enabled": sr.enabled,
            "oos": summarise(verified(sr.oos)).as_dict(),
            "windows": [
                {
                    "test": f"{w.window.test_start}..{w.window.test_end}",
                    "params": w.selection.params.key() if w.selection.params else None,
                    "eligible_combos": w.selection.eligible,
                    "train_trades": w.selection.trades,
                    "smoothed_train_expectancy": round(w.selection.smoothed, 2),
                    "oos": summarise(verified(w.oos)).as_dict(),
                }
                for w in sr.windows
            ],
        }
        data["final_params"][side.value] = sr.final.params.key() if sr.final.params else None

    md: list[str] = []
    meta = data["meta"]
    md.append(f"# M3 research report: {wf.family.name.upper()}  ({gate.status})\n")
    md.append(
        f"Spec v{SPEC_VERSION} · charge model `{CHARGE_MODEL_VERSION}` · data hash "
        f"`{meta.get('data_hash', '')[:16]}` · config `{meta.get('config_hash', '')[:16]}` · "
        f"git `{meta.get('git_sha', '')[:10]}` · dataset `{meta.get('dataset', '')}` · "
        f"searches {wf.searches}\n"
    )
    if meta.get("synthetic"):
        md.append(
            "> **Synthetic data.** This report exercises the pipeline on generated bars. "
            "Its numbers say nothing about any strategy.\n"
        )
    md.append(
        "Fill reference: the execution bar's open is treated as the mid (trade prints "
        "alternate between bid and ask). Spread and MIS short eligibility are estimated for "
        "every trade.\n"
    )
    md.append("## Gate\n")
    md.append(
        _table(
            ["#", "Criterion", "Verdict", "Value", "Rule"],
            [[c.id, c.name, c.verdict.value.upper(), c.value, c.rule] for c in gate.criteria],
        )
    )
    md.append("\n## Walk-forward plan\n")
    md.append(
        f"Data {wf.plan.first} to D_end {wf.plan.d_end}; holdout from "
        f"{wf.plan.holdout_start}; {len(wf.plan.windows)} test windows of "
        f"{wf.plan.test_months} months. {wf.plan.note}\n"
    )
    for side, sr in wf.sides.items():
        md.append(
            f"\n### {side.value}: {'enabled' if sr.enabled else 'DISABLED (OOS expectancy <= 0)'}\n"
        )
        md.append(
            _table(
                [
                    "Test window",
                    "Selected",
                    "Eligible",
                    "Train trades",
                    "OOS trades",
                    "OOS net",
                    "OOS exp.",
                ],
                [
                    [
                        f"{w.window.test_start}..{w.window.test_end}",
                        w.selection.params.key() if w.selection.params else "none (<60 trades)",
                        w.selection.eligible,
                        w.selection.trades,
                        len(verified(w.oos)),
                        round(summarise(verified(w.oos)).net, 2),
                        round(summarise(verified(w.oos)).expectancy, 2),
                    ]
                    for w in sr.windows
                ],
            )
        )
        md.append(
            f"\nHoldout parameters (last 12 months before the holdout): "
            f"`{sr.final.params.key() if sr.final.params else 'none'}`\n"
        )
    md.append("\n## Out-of-sample results (verified-label trades)\n")
    md.append(_table(["Metric", "Value"], [[k, v] for k, v in s.as_dict().items()]))
    md.append(
        f"\nLongest losing streak {longest_losing_streak(oos)}; worst cumulative loss "
        f"Rs {worst_cumulative_loss([t.net_pnl for t in ordered(oos)]):,.0f} against the "
        f"Rs {VENTURE_STOP:,.0f} venture stop.\n"
    )
    if block:
        md.append(
            f"Block bootstrap (5-day, sensitivity): lower 95% {block.lower:.2f}, "
            f"upper {block.upper:.2f}.\n"
        )
    sections: list[tuple[str, dict[str, Any]]] = [
        ("By side", group_by(oos, lambda t: t.side.value)),
        ("By month", group_by(oos, lambda t: t.day.strftime("%Y-%m"))),
        ("By liquidity bucket", group_by(oos, lambda t: t.bucket)),
        ("By entry hour", group_by(oos, entry_hour)),
        ("By exit reason", group_by(oos, lambda t: t.exit_reason.value)),
        ("By gap size", group_by(oos, lambda t: "n/a" if t.gap is None else gap_bucket(t.gap))),
        (
            "Expiry day vs other days",
            group_by(oos, lambda t: "expiry" if t.day in expiries else "other"),
        ),
    ]
    for title, groups in sections:
        md.append(f"\n### {title}\n")
        md.append(_table(["Group", "Trades", "Net", "Exp.", "PF", "Win"], _summary_rows(groups)))
    md.append("\n### Cost scenarios (walk-forward OOS, verified)\n")
    rows = [["base", *_summary_rows({"": s})[0][1:]]]
    for name, trades in inp.scenarios.items():
        rows.append([name, *_summary_rows({"": summarise(verified(trades))})[0][1:]])
    md.append(_table(["Scenario", "Trades", "Net", "Exp.", "PF", "Win"], rows))
    data["scenarios"] = {k: summarise(verified(v)).as_dict() for k, v in inp.scenarios.items()}
    if inp.no_index_filter is not None:
        ns = summarise(verified(inp.no_index_filter))
        md.append("\n### Diagnostic: without the index-direction filter (never used to select)\n")
        md.append(_table(["Metric", "Value"], [[k, v] for k, v in ns.as_dict().items()]))
        data["no_index_filter"] = ns.as_dict()
    if inp.benchmark is not None:
        bs = summarise(inp.benchmark)
        md.append(
            "\n### Nifty 500 benchmark (robustness only, never achievable performance; "
            "short results carry an extra MIS caveat)\n"
        )
        md.append(_table(["Metric", "Value"], [[k, v] for k, v in bs.as_dict().items()]))
        data["benchmark"] = bs.as_dict()
    if inp.robustness is not None:
        md.append("\n### Robustness (+-20%, pre-holdout, holdout parameters)\n")
        md.append(_table(["Variant", "PF"], [[k, round(v, 3)] for k, v in inp.robustness.items()]))
        data["robustness"] = {k: round(v, 4) for k, v in inp.robustness.items()}
    md.append("\n### Worst days\n")
    md.append(_table(["Day", "Net"], [[d, v] for d, v in worst_days(oos)]))
    md.append("\n### Monthly net\n")
    md.append(_table(["Month", "Net"], list(monthly_net(oos).items())))
    md.append("\n### Skipped signals and universe exclusions\n")
    md.append(_table(["Reason", "Count"], sorted(inp.skips.items())))
    md.append("")
    md.append(
        _table(["Universe exclusion (instrument-days)", "Count"], sorted(inp.excluded.items()))
    )
    data["skips"] = dict(sorted(inp.skips.items()))
    data["excluded"] = dict(sorted(inp.excluded.items()))
    md.append("\n## Data completeness and survivorship (M2 report)\n")
    md.append(
        inp.completeness_md
        or "_Not attached. Real-data runs must attach the M2 "
        "completeness report, including survivorship cohorts._"
    )
    return "\n".join(md) + "\n", data


def dumps(data: dict[str, Any]) -> str:
    return json.dumps(data, indent=2, sort_keys=True, default=str) + "\n"


__all__ = [
    "ReportInputs",
    "build_report",
    "dumps",
    "monthly_expiry",
    "trades_csv",
    "trades_hash",
]
