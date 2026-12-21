"""``algot backtest ...`` commands (M3). No command here can place an order.

  algot backtest run      --env backtest --family orb --side long [--params n=15,k=2] ...
  algot backtest research --env backtest --family orb [--d-end 2026-11-30] ...
  algot backtest holdout  --env backtest --family orb --report <report.json> --confirm-holdout
  algot backtest movers   --env paper [--date 2026-12-15] [--top 10]   (diagnostics, no trades)

``--synthetic`` replaces the database with the generated test market (no data or keys
needed); with ``--no-record`` nothing is written to the database either.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

from algot.backtest.dataset import Dataset
from algot.backtest.families import FAMILIES, Family, parse_params
from algot.backtest.metrics import summarise
from algot.backtest.report import dumps, trades_csv, trades_hash
from algot.backtest.research import run_holdout, run_research
from algot.backtest.runner import HoldoutError, RunSpec, run_backtest
from algot.backtest.synthetic import SyntheticConfig, make_dataset
from algot.backtest.universe import CompliancePolicy
from algot.backtest.walkforward import plan_windows
from algot.domain.types import Side
from algot.persistence.db import REPO_ROOT
from algot.risk.costs import CHARGE_MODEL_VERSION, SCENARIOS
from algot.settings import ConfigError, Settings
from algot.strategy.base import SPEC_VERSION

Common = Callable[[argparse.ArgumentParser], None]


def add_parser(sub: Any, common: Common) -> None:
    bt = sub.add_parser("backtest", help="M3 research backtests (no order code)")
    bsub = bt.add_subparsers(dest="backtest_command", required=True)

    def cmd(name: str, help_: str) -> argparse.ArgumentParser:
        p: argparse.ArgumentParser = bsub.add_parser(name, help=help_)
        common(p)
        p.add_argument("--family", choices=sorted(FAMILIES), required=True)
        p.add_argument("--synthetic", action="store_true", help="use the generated test market")
        p.add_argument("--synthetic-days", type=int, default=760)
        p.add_argument("--synthetic-instruments", type=int, default=8)
        p.add_argument("--no-record", action="store_true", help="do not write a runs row")
        p.add_argument("--out", type=Path, help="output directory (default research.output_dir)")
        return p

    run = cmd("run", "one parameter set over a period")
    run.add_argument("--side", choices=["long", "short", "both"], default="both")
    run.add_argument("--params", default="", help="e.g. n=15,k=2,stop=or_mid,target=none")
    run.add_argument("--from", dest="start", type=date.fromisoformat)
    run.add_argument("--to", dest="end", type=date.fromisoformat)
    run.add_argument("--scenario", choices=sorted(SCENARIOS), default="base")
    run.add_argument(
        "--exploratory",
        action="store_true",
        help="keep instrument-days without compliance evidence, labelled estimated "
        "(diagnostics only; never part of the gate)",
    )

    res = cmd("research", "walk-forward, scenarios, robustness and the gate (no holdout)")
    res.add_argument("--data-start", type=date.fromisoformat)
    res.add_argument("--d-end", type=date.fromisoformat)
    res.add_argument("--completeness", type=Path, help="M2 completeness report (Markdown)")

    pre = bsub.add_parser(
        "precheck", help="F0: counts-only cost-rule feasibility (spec v1.3 s6, v1.4 s6)"
    )
    common(pre)
    pre.add_argument(
        "--families",
        default="g1,g2",
        help="comma-separated: g1, g2, orb_t (orb is added with orb_t as a reference)",
    )
    pre.add_argument("--synthetic", action="store_true", help="use the generated test market")
    pre.add_argument("--synthetic-days", type=int, default=760)
    pre.add_argument("--synthetic-instruments", type=int, default=8)
    pre.add_argument("--no-record", action="store_true", help="do not write a runs row")
    pre.add_argument("--data-start", type=date.fromisoformat)
    pre.add_argument("--d-end", type=date.fromisoformat)
    pre.add_argument("--out", type=Path, help="output directory (default research.output_dir)")

    hold = cmd("holdout", "the one holdout run for a family (spends it)")
    hold.add_argument("--report", type=Path, required=True, help="research report.json")
    hold.add_argument("--confirm-holdout", action="store_true")

    mov = bsub.add_parser(
        "movers", help="a session's top gainers and losers and why each was or was not traded"
    )
    common(mov)
    mov.add_argument("--date", type=date.fromisoformat, help="session (default: latest loaded)")
    mov.add_argument("--top", type=int, default=10, help="movers each way (default 10)")
    mov.add_argument("--synthetic", action="store_true", help="use the generated test market")
    mov.add_argument("--synthetic-days", type=int, default=40)
    mov.add_argument("--synthetic-instruments", type=int, default=8)
    mov.add_argument("--out", type=Path, help="output directory (default research.output_dir)")


def _dataset(args: argparse.Namespace, settings: Settings, start: date, end: date) -> Dataset:
    if args.synthetic:
        cfg = SyntheticConfig(
            days=args.synthetic_days, instruments=args.synthetic_instruments, start=start
        )
        return make_dataset(cfg)
    from algot.backtest.db import DbDataset
    from algot.persistence.db import create_db_engine

    engine = create_db_engine(settings.require_database_url())
    # Spec v1.2 section 14: D uses the previous session's F&O list, as the engine does.
    return DbDataset(engine, start, end, fo_membership_from_previous_session=True)


def _out_dir(args: argparse.Namespace, settings: Settings, name: str) -> Path:
    base = args.out or REPO_ROOT / settings.config.research.output_dir
    path = Path(base) / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def _write(path: Path, text: str) -> str:
    path.write_text(text, encoding="utf-8")
    return hashlib.sha256(text.encode()).hexdigest()


class _Recorder:
    """Writes the runs row unless --no-record (allowed only with --synthetic)."""

    def __init__(self, args: argparse.Namespace, settings: Settings) -> None:
        self.enabled = not args.no_record
        if args.no_record and not args.synthetic:
            raise ConfigError("--no-record is only allowed with --synthetic data")
        self.settings = settings
        self.run_id: str | None = None
        self.engine: Any = None

    def start(self, family: str, data_hash: str, holdout: bool, notes: dict[str, Any]) -> str:
        from algot.backtest import store
        from algot.persistence.db import create_db_engine

        git = store.git_sha(REPO_ROOT)
        notes = {**notes, "git_sha": git}
        if not self.enabled:
            self.run_id = (
                "local-" + hashlib.sha256(json.dumps(notes, default=str).encode()).hexdigest()[:12]
            )
            return git
        self.engine = create_db_engine(self.settings.require_database_url())
        with self.engine.begin() as conn:
            cv = store.config_version(conn, self.settings.config_hash, self.settings.config_text)
            rid = store.start_run(
                conn,
                git=git,
                config_version_id=cv,
                data_hash=data_hash,
                family=family,
                holdout=holdout,
                notes=notes,
            )
        self.run_id = str(rid)
        return git

    def finish(self, status: str, notes: dict[str, Any]) -> None:
        if not self.enabled or self.run_id is None:
            return
        import uuid

        from algot.backtest import store

        with self.engine.begin() as conn:
            store.finish_run(conn, uuid.UUID(self.run_id), status, notes)


def _sides(text: str) -> list[Side]:
    return {"long": [Side.LONG], "short": [Side.SHORT], "both": [Side.LONG, Side.SHORT]}[text]


def _meta(args: argparse.Namespace, settings: Settings, ds: Dataset, git: str) -> dict[str, Any]:
    return {
        "dataset": ds.name,
        "data_hash": ds.data_hash(),
        "config_hash": settings.config_hash,
        "git_sha": git,
        "synthetic": bool(args.synthetic),
        "seed": settings.config.research.bootstrap_seed,
    }


def movers(args: argparse.Namespace, settings: Settings) -> int:
    """Diagnostics for one session (no trades, no runs row). Refuses holdout sessions."""
    from algot.backtest.movers import movers_report, rows_csv, rows_markdown

    rc = settings.config.research
    if args.top < 1:
        raise ConfigError("--top must be at least 1")
    if args.synthetic:
        ds: Dataset = make_dataset(
            SyntheticConfig(days=args.synthetic_days, instruments=args.synthetic_instruments)
        )
        day = args.date or ds.sessions()[-1]
    else:
        from algot.backtest.db import DbDataset
        from algot.backtest.walkforward import holdout_start_for
        from algot.persistence.db import create_db_engine

        engine = create_db_engine(settings.require_database_url())
        day = args.date or _latest_session(engine)
        if rc.d_end is not None and holdout_start_for(rc.d_end) <= day <= rc.d_end:
            raise ConfigError(
                f"{day} is in the holdout ({holdout_start_for(rc.d_end)} to {rc.d_end}); "
                "strategy diagnostics there would spoil it (spec section 9)"
            )
        ds = DbDataset(engine, day, day, fo_membership_from_previous_session=True)
    if day not in ds.calendar():
        raise ConfigError(f"{day} is not a NORMAL session in the trading calendar")
    rows = movers_report(ds, day, top=args.top)
    out = _out_dir(args, settings, f"movers-{day.isoformat()}")
    _write(out / "movers.csv", rows_csv(rows))
    md = rows_markdown(rows, day)
    _write(out / "movers.md", md)
    print(md)
    return 0


def _latest_session(engine: Any) -> date:
    """The newest session with research (kite_hist) minute candles."""
    from sqlalchemy import func, select

    from algot.persistence.models import Candle1m, table_of

    c = table_of(Candle1m)
    with engine.connect() as conn:
        ts = conn.execute(select(func.max(c.c.ts)).where(c.c.source == "kite_hist")).scalar()
    if ts is None:
        raise ConfigError("no kite_hist candles loaded")
    from algot.clock import IST

    d: date = ts.astimezone(IST).date()
    return d


def precheck(args: argparse.Namespace, settings: Settings) -> int:
    """F0 (spec v1.3 section 6): counts only, pre-holdout sessions only, no P&L."""
    from algot.backtest.precheck import (
        CONFIGS,
        SCALED_FAMILIES,
        holdout_scale,
        precheck_markdown,
        run_precheck,
        summarise_precheck,
    )

    fams = tuple(f.strip() for f in args.families.split(",") if f.strip())
    if "orb_t" in fams and "orb" not in fams:
        fams = (*fams, "orb")
    unknown = [f for f in fams if f not in CONFIGS]
    if unknown:
        raise ConfigError(f"precheck: unknown families {unknown}")

    rc = settings.config.research
    first = args.data_start or rc.data_start
    d_end = args.d_end or rc.d_end
    if args.synthetic:
        first = first or date(2023, 1, 2)
        ds = _dataset(args, settings, first, first)
        d_end = args.d_end or ds.sessions()[-1]
    elif first is None or d_end is None:
        raise ConfigError("precheck needs research.data_start and research.d_end")
    else:
        ds = _dataset(args, settings, first, d_end)
    plan = plan_windows(first, d_end)
    rec = _Recorder(args, settings)
    spec = "1.4" if "orb_t" in fams else SPEC_VERSION
    notes = {"kind": "precheck_f0", "spec_version": spec, "d_end": d_end, "families": fams}
    git = rec.start("f0", ds.data_hash(), False, notes)
    cells = run_precheck(ds, plan, fams)
    factor = holdout_scale(plan)
    summary = summarise_precheck(cells, {f: factor for f in fams if f in SCALED_FAMILIES})
    meta = {"data_hash": ds.data_hash(), "git_sha": git}
    out = _out_dir(args, settings, rec.run_id or "precheck")
    md = precheck_markdown(cells, summary, plan, meta)
    _write(out / "precheck.md", md)
    _write(out / "precheck.json", dumps({"summary": summary, "meta": meta}))
    rec.finish("COMPLETED", {**notes, "out": str(out)})
    print(md)
    return 0


def run(args: argparse.Namespace, settings: Settings) -> int:
    if args.backtest_command == "movers":
        return movers(args, settings)
    if args.backtest_command == "precheck":
        return precheck(args, settings)
    family: Family = FAMILIES[args.family]
    if not family.grid and args.backtest_command != "run":
        raise ConfigError(
            f"{family.name} is multi-strategy v0.1: single `run` only (no walk-forward, no holdout)"
        )
    rc = settings.config.research
    rec = _Recorder(args, settings)
    if args.backtest_command == "run":
        start = args.start or rc.data_start or date(2023, 1, 2)
        end = args.end or rc.d_end or date.today()  # noqa: DTZ011 - a default only
        ds = _dataset(args, settings, start, end)
        params = parse_params(family, args.params)
        holdout_start = None
        if rc.d_end is not None and not args.synthetic:
            from algot.backtest.walkforward import holdout_start_for

            holdout_start = holdout_start_for(rc.d_end)
        spec = RunSpec(
            start=start,
            end=end,
            scenario=SCENARIOS[args.scenario],
            holdout_start=holdout_start,
            compliance=CompliancePolicy.ESTIMATE
            if args.exploratory
            else CompliancePolicy.FAIL_CLOSED,
        )
        notes = {
            "kind": "run",
            "compliance": spec.compliance.value,
            "params": params.key(),
            "spec_version": family.spec_version,
            "charge_model": CHARGE_MODEL_VERSION,
            "scenario": args.scenario,
            "period": f"{start}..{end}",
        }
        rec.start(family.name, ds.data_hash(), False, notes)
        sides = _sides(args.side)
        try:
            result = run_backtest(ds, lambda: [family.make(s, params) for s in sides], spec)
        except HoldoutError as exc:
            rec.finish("ABORTED", {**notes, "error": str(exc)})
            raise ConfigError(str(exc)) from exc
        out = _out_dir(args, settings, rec.run_id or "run")
        sha = _write(out / "trades.csv", trades_csv(result.trades))
        summary = summarise(result.trades).as_dict()
        gaps = {k: len(v) for k, v in ds.compliance_gaps(start, end).items()}
        _write(
            out / "summary.json",
            dumps(
                {
                    "summary": summary,
                    "skips": dict(result.skips),
                    "excluded": dict(sorted(result.excluded.items())),
                    "compliance": spec.compliance.value,
                    "compliance_missing_sessions": gaps,
                    "gate_eligible": False,  # a single run never counts toward the gate
                }
            ),
        )
        rec.finish("COMPLETED", {**notes, "trades_sha256": sha, "out": str(out), **summary})
        print(json.dumps({"run": rec.run_id, "out": str(out), **summary}, default=str))
        return 0

    if args.backtest_command == "research":
        first = args.data_start or rc.data_start
        d_end = args.d_end or rc.d_end
        if args.synthetic:
            first = first or date(2023, 1, 2)
            ds = _dataset(args, settings, first, first)
            d_end = args.d_end or ds.sessions()[-1]
        elif first is None or d_end is None:
            raise ConfigError("research needs research.data_start and research.d_end (spec 8.1)")
        else:
            ds = _dataset(args, settings, first, d_end)
        notes = {
            "kind": "research",
            "spec_version": family.spec_version,
            "charge_model": CHARGE_MODEL_VERSION,
            "d_end": d_end,
            "data_start": first,
        }
        git = rec.start(family.name, ds.data_hash(), False, notes)
        completeness = args.completeness.read_text("utf-8") if args.completeness else None
        res = run_research(
            ds,
            family,
            first=first,
            d_end=d_end,
            run_meta=_meta(args, settings, ds, git),
            seed=rc.bootstrap_seed,
            resamples=rc.bootstrap_resamples,
            vps_monthly=float(rc.vps_monthly_inr) if rc.vps_monthly_inr is not None else None,
            completeness_md=completeness,
        )
        out = _out_dir(args, settings, rec.run_id or "research")
        res.report["meta"]["run_id"] = rec.run_id
        sha = _write(out / "trades_oos.csv", trades_csv(res.oos))
        # Diagnostic only, not hashed or gated: every walk-forward OOS trade of both sides,
        # including disabled sides and unverified labels (trades_oos.csv holds the gate's set).
        _write(out / "trades_oos_all.csv", trades_csv(res.wf.oos(enabled_only=False)))
        _write(out / "report.md", res.report_md)
        _write(out / "report.json", dumps(res.report))
        rec.finish(
            "COMPLETED", {**notes, "status": res.gate.status, "trades_sha256": sha, "out": str(out)}
        )
        print(json.dumps({"run": rec.run_id, "out": str(out), "gate": res.gate.status}))
        return 0

    # holdout
    if not args.confirm_holdout:
        raise ConfigError("the holdout is spent once per family, ever; add --confirm-holdout")
    if args.no_record:
        raise ConfigError("the holdout run is always recorded")
    report = json.loads(args.report.read_text("utf-8"))
    if report["meta"]["family"] != family.name:
        raise ConfigError("report is for another family")
    first = date.fromisoformat(report["plan"]["first"])
    d_end = date.fromisoformat(report["plan"]["d_end"])
    plan = plan_windows(first, d_end)
    frozen = {
        Side(side): parse_params(family, report["final_params"][side])
        for side, info in report["sides"].items()
        if info["enabled"] and report["final_params"].get(side)
    }
    if not frozen:
        raise ConfigError("no enabled side with frozen parameters in the report")
    ds = _dataset(args, settings, first if args.synthetic else plan.holdout_start, d_end)
    holes = {k: v for k, v in ds.compliance_gaps(plan.holdout_start, d_end).items() if v}
    if holes:
        # The holdout is spent once; never spend it on sessions that cannot count.
        raise ConfigError(
            "refusing to spend the holdout: compliance evidence is missing for "
            + "; ".join(f"{k} {len(v)} sessions (first {min(v)})" for k, v in sorted(holes.items()))
            + " (algot data compliance-coverage)"
        )
    notes = {
        "kind": "holdout",
        "family": family.name,
        "holdout_family": family.holdout_name,
        "spec_version": family.spec_version,
        "research_run": report["meta"].get("run_id"),
        "params": {s.value: p.key() for s, p in frozen.items()},
    }
    try:
        rec.start(family.holdout_name, ds.data_hash(), True, notes)
    except HoldoutError as exc:
        raise ConfigError(str(exc)) from exc
    trades = run_holdout(ds, family, frozen, plan)
    out = _out_dir(args, settings, rec.run_id or "holdout")
    sha = _write(out / "trades_holdout.csv", trades_csv(trades))
    summary = summarise([t for t in trades if t.verified]).as_dict()
    _write(out / "holdout.json", dumps({"summary": summary, "trades_sha256": trades_hash(trades)}))
    rec.finish("COMPLETED", {**notes, "trades_sha256": sha, "out": str(out), **summary})
    print(json.dumps({"run": rec.run_id, "out": str(out), **summary}, default=str))
    return 0


__all__ = ["add_parser", "run"]
