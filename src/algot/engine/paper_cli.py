"""``algot paper replay``: a paper session on replayed prices (M4b).

  algot paper replay --env paper --synthetic [--day-index N] [--days K]
  algot paper replay --env paper --recording var/data/ticks/2026-12-14.ndjson --day 2026-12-14

Both run the same session code as live paper trading with the paper broker and a simulated
clock, and record ``backtest``-mode runs (never the paper ledger or venture stop). The
synthetic market writes synthetic instruments, so it needs a database whose name ends in
``_test`` or ``_scratch``. Strategies use their frozen default parameters until research
picks a parameter set.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from algot.backtest.families import FAMILIES
from algot.backtest.synthetic import SyntheticConfig, make_dataset
from algot.backtest.universe import UniverseBuilder
from algot.domain.types import Side
from algot.engine.replay import (
    ReplayError,
    default_plan,
    ensure_scratch_database,
    recorded_events,
    run_replay_day,
    synthetic_events,
    synthetic_universe,
    upsert_synthetic_instruments,
)
from algot.engine.session import SessionRefused, plan_session
from algot.marketdata.calendar import CalendarError, NseCalendar
from algot.persistence.db import create_db_engine
from algot.settings import ConfigError, Settings
from algot.strategy.base import Strategy

LOOKBACK_DAYS = 60  # calendar days of history for ATR and RVOL before a recorded day


def add_parser(sub: Any, common: Callable[[argparse.ArgumentParser], None]) -> None:
    paper = sub.add_parser("paper", help="paper trading sessions (M4)")
    paper_sub = paper.add_subparsers(dest="paper_command", required=True)
    p = paper_sub.add_parser("replay", help="run one paper session on replayed prices")
    common(p)
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--synthetic", action="store_true", help="the generated test market")
    src.add_argument("--recording", type=Path, help="tick file from 'algot data record'")
    p.add_argument("--day", type=date.fromisoformat, help="trading day of the recording")
    p.add_argument("--day-index", type=int, default=20, help="synthetic session to replay")
    p.add_argument("--days", type=int, default=40, help="synthetic sessions to generate")
    p.add_argument("--families", default="orb,vwap")
    p.add_argument("--sides", default="long,short")


def _strategies(args: argparse.Namespace) -> list[Strategy]:
    out: list[Strategy] = []
    for name in args.families.split(","):
        fam = FAMILIES[name.strip()]
        for side in args.sides.split(","):
            out.append(fam.make(Side(side.strip().upper()), fam.defaults))
    return out


def run(args: argparse.Namespace, settings: Settings) -> int:
    db = create_db_engine(settings.require_database_url())
    try:
        summary = asyncio.run(_replay(args, settings, db))
    except (ReplayError, SessionRefused, CalendarError) as exc:
        print(f"replay refused: {exc}")
        return 1
    finally:
        db.dispose()
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


async def _replay(args: argparse.Namespace, settings: Settings, db: Any) -> dict[str, Any]:
    strategies = _strategies(args)
    if args.synthetic:
        ensure_scratch_database(db)
        ds = make_dataset(SyntheticConfig(days=args.days))
        day = ds.sessions()[args.day_index]
        upsert_synthetic_instruments(db, ds, day)
        uni = synthetic_universe(ds, day)
        result = await run_replay_day(
            db=db,
            settings=settings,
            universe=uni,
            events=synthetic_events(ds, day, [*uni.members, ds.index_token]),
            strategies=strategies,
            plan=default_plan(day, settings),
            index_token=ds.index_token,
            notes=f"paper replay synthetic {day}",
        )
    else:
        if args.day is None:
            raise ConfigError("--recording needs --day")
        from algot.backtest.db import DbDataset

        day = args.day
        session_day = NseCalendar.load().day(day, "FO")
        plan = plan_session(
            day, session_day.open_time, session_day.close_time, settings.config.session
        )
        ds_db = DbDataset(db, day - timedelta(days=LOOKBACK_DAYS), day)
        if day not in ds_db.calendar():
            raise ReplayError(f"{day} is not in trading_calendar; run 'algot data calendar-sync'")
        uni = UniverseBuilder(ds_db).build(day)  # fail closed on missing compliance data
        result = await run_replay_day(
            db=db,
            settings=settings,
            universe=uni,
            events=recorded_events(args.recording),
            strategies=strategies,
            plan=plan,
            index_token=ds_db.index_token,
            notes=f"paper replay {args.recording.name}",
        )
    return {"run_id": str(result.run_id), **result.summary}


__all__ = ["add_parser", "run"]
