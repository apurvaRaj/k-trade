"""``algot ops``: operator commands for the running engine (FR-12, ADR-0011).

  algot ops kill    --env paper [--reason TEXT] [--wait SECONDS]
  algot ops flatten --env paper [--reason TEXT] [--wait SECONDS]
  algot ops pause   --env paper [--reason TEXT] [--wait SECONDS]
  algot ops resume  --env paper [--reason TEXT] [--wait SECONDS]
  algot ops unblock --env paper  --reason TEXT  [--wait SECONDS]
  algot ops status  --env paper

Each command inserts a ``commands`` row (source ``cli``); the engine applies it within a
second and records the result with an audit event. ``--wait`` prints the result once the
engine has applied it. Telegram and the API write the same rows in M5.
"""

from __future__ import annotations

import argparse
import json
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from sqlalchemy import Engine, select

from algot.clock import WallClock
from algot.engine.commands import COMMAND_NAMES, command_status, submit_command
from algot.engine.session import BLOCK_EVENT, UNBLOCK_EVENT
from algot.persistence.db import create_db_engine
from algot.persistence.models import AlertOutbox, Command, Event, Reconciliation, table_of
from algot.settings import Settings


def add_parser(sub: Any, common: Callable[[argparse.ArgumentParser], None]) -> None:
    ops = sub.add_parser("ops", help="operator commands for the running engine")
    ops_sub = ops.add_subparsers(dest="ops_command", required=True)
    for name in COMMAND_NAMES:
        p = ops_sub.add_parser(name, help=f"ask the engine to {name}")
        common(p)
        p.add_argument("--reason", default="", required=name == "unblock")
        p.add_argument("--wait", type=float, default=0, help="seconds to wait for the result")
    common(ops_sub.add_parser("status", help="blocks, breakers, commands and alerts"))


def ops_status(db: Engine) -> dict[str, Any]:
    ev, cmd = table_of(Event), table_of(Command)
    rec, out = table_of(Reconciliation), table_of(AlertOutbox)
    since = WallClock().now() - timedelta(days=1)
    with db.begin() as conn:
        last_block = conn.execute(
            select(ev.c.id, ev.c.payload)
            .where(ev.c.type == BLOCK_EVENT)
            .order_by(ev.c.id.desc())
            .limit(1)
        ).one_or_none()
        last_unblock = conn.execute(
            select(ev.c.id).where(ev.c.type == UNBLOCK_EVENT).order_by(ev.c.id.desc()).limit(1)
        ).scalar_one_or_none()
        control = conn.execute(
            select(ev.c.type, ev.c.payload, ev.c.occurred_at)
            .where(
                ev.c.type.in_(
                    ("KILL_SWITCH", "ENTRIES_PAUSED", "ENTRIES_RESUMED", "BREAKER_TRIPPED")
                ),
                ev.c.occurred_at >= since,
            )
            .order_by(ev.c.id)
        ).all()
        commands = conn.execute(
            select(cmd.c.command, cmd.c.status, cmd.c.created_at, cmd.c.result)
            .order_by(cmd.c.created_at.desc())
            .limit(5)
        ).all()
        recon = conn.execute(
            select(rec.c.trigger, rec.c.outcome, rec.c.finished_at)
            .order_by(rec.c.finished_at.desc())
            .limit(1)
        ).one_or_none()
        pending_alerts = conn.execute(
            select(out.c.status, out.c.severity, out.c.body)
            .where(out.c.status != "SENT")
            .order_by(out.c.id.desc())
            .limit(5)
        ).all()
    blocked = last_block is not None and (last_unblock is None or last_unblock < last_block[0])
    return {
        "next_session_blocked": blocked,
        "block": last_block[1] if blocked and last_block is not None else None,
        "last_24h_controls": [
            {"type": t, "at": a.isoformat(), **{k: p.get(k) for k in ("breaker", "reason")}}
            for t, p, a in control
        ],
        "recent_commands": [
            {"command": c, "status": s, "at": a.isoformat(), "result": r} for c, s, a, r in commands
        ],
        "last_reconciliation": None
        if recon is None
        else {"trigger": recon[0], "outcome": recon[1], "at": recon[2].isoformat()},
        "unsent_alerts": [{"status": s, "severity": v, "body": b} for s, v, b in pending_alerts],
    }


def run(args: argparse.Namespace, settings: Settings) -> int:
    db = create_db_engine(settings.require_database_url())
    try:
        if args.ops_command == "status":
            print(json.dumps(ops_status(db), indent=2, default=str))
            return 0
        cid = submit_command(db, args.ops_command, {"reason": args.reason}, source="cli")
        print(f"{args.ops_command}: queued as {cid}")
        deadline = time.monotonic() + args.wait
        status, result = command_status(db, cid)
        while status in ("PENDING", "RUNNING") and time.monotonic() < deadline:
            time.sleep(0.5)
            status, result = command_status(db, cid)
        print(json.dumps({"status": status, "result": result}, default=str))
        return 0 if status in ("PENDING", "RUNNING", "DONE") else 1
    finally:
        db.dispose()


__all__ = ["add_parser", "run"]
