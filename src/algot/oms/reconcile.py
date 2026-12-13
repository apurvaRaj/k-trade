"""Reconciliation: the broker's book against the database (FR-11, A-ACCOUNT).

Runs at start-up (before any entry), every minute, and at the end of the day. It first syncs
the OMS with the broker (which records any execution the engine missed), then compares:

- **Positions.** Broker net quantity per instrument against the sum of this run's open
  positions. A broker position on an instrument AlgoT never ordered today is a *foreign
  position* (the account must be AlgoT-only in market hours, A-ACCOUNT); any other
  difference is a *position mismatch*.
- **Orders.** A broker order whose tag is not an AlgoT order is a *foreign order*. An order
  the database thinks is working but the broker does not have is *missing at the broker*.
  An order whose filled quantity differs after the sync is a *fill mismatch*.
- **Ledger.** Each position's net quantity must equal the sum of its executions.

Orders still PENDING_SUBMIT or UNKNOWN are looked up by tag; they are reported but are not a
mismatch, because UNKNOWN already blocks entries (A-UNKNOWN-LIVE).

The outcome is CLEAN, RESOLVED (the sync recorded something the engine had missed, and the
books then agree) or MISMATCH. Every run writes a ``reconciliations`` row; a mismatch also
writes a ``RECONCILIATION_MISMATCH`` event with a CRITICAL alert.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import Engine, func, insert, select

from algot.alerts.outbox import event_with_alert
from algot.broker.orders import OrderBroker
from algot.oms import store
from algot.oms.manager import OrderManager
from algot.persistence.models import Reconciliation, table_of

Trigger = Literal["startup", "minute", "eod", "manual"]
Outcome = Literal["CLEAN", "RESOLVED", "MISMATCH"]
RECONCILIATIONS = table_of(Reconciliation)


@dataclass(frozen=True, slots=True)
class ReconResult:
    trigger: Trigger
    outcome: Outcome
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def mismatch(self) -> bool:
        return self.outcome == "MISMATCH"

    @property
    def foreign(self) -> bool:
        return bool(self.details.get("foreign_positions") or self.details.get("foreign_orders"))


def _algot_tags(conn: Any, tags: list[str]) -> set[str]:
    if not tags:
        return set()
    rows = conn.execute(select(store.ORDERS.c.tag).where(store.ORDERS.c.tag.in_(tags))).all()
    return {r[0] for r in rows}


def _ledger_breaks(conn: Any, run_id: uuid.UUID) -> list[str]:
    p, o, e = store.POSITIONS, store.ORDERS, store.EXECUTIONS
    sums = (
        select(o.c.position_id, func.coalesce(func.sum(e.c.signed_qty), 0).label("q"))
        .select_from(o.join(e, e.c.order_id == o.c.id))
        .where(o.c.run_id == run_id)
        .group_by(o.c.position_id)
        .subquery()
    )
    rows = conn.execute(
        select(p.c.id, p.c.net_qty, func.coalesce(sums.c.q, 0))
        .select_from(p.outerjoin(sums, sums.c.position_id == p.c.id))
        .where(p.c.run_id == run_id)
    ).all()
    return [str(r[0]) for r in rows if int(r[1]) != int(r[2])]


async def reconcile(
    db: Engine,
    broker: OrderBroker,
    oms: OrderManager,
    *,
    trigger: Trigger,
    now: Callable[[], datetime],
    mode: str = "paper",
) -> ReconResult:
    started = now()
    with db.begin() as conn:
        before = len(store.recorded_trade_ids(conn, oms.run_id))
        pending = [
            r.id
            for r in store.run_orders(conn, oms.run_id)
            if r.state.submission in ("PENDING_SUBMIT", "UNKNOWN")
        ]
    resolved_tags = 0
    for order_id in pending:
        resolved_tags += await oms.resolve_by_tag(order_id, after_restart=trigger == "startup")
    await oms.sync()

    broker_orders = list(await broker.orders())
    broker_net = await broker.net_positions()
    details: dict[str, Any] = {}
    with db.begin() as conn:
        after = len(store.recorded_trade_ids(conn, oms.run_id))
        local = store.run_orders(conn, oms.run_id)
        by_tag = {r.tag: r for r in local}
        known = _algot_tags(conn, [o.tag for o in broker_orders])
        foreign_orders = sorted(
            o.broker_order_id
            for o in broker_orders
            if o.tag not in known and o.status not in ("CANCELLED", "REJECTED")
        )
        ours_today = {r.instrument_token for r in local} | {
            o.instrument_token for o in broker_orders if o.tag in known
        }
        internal: dict[int, int] = {}
        for token, net, _avg in store.open_position_marks(conn, oms.run_id):
            internal[token] = internal.get(token, 0) + net
        foreign_positions: list[int] = []
        position_mismatch: dict[str, list[int]] = {}
        for token in sorted(set(broker_net) | set(internal)):
            b, i = broker_net.get(token, 0), internal.get(token, 0)
            if b == i:
                continue
            if token not in ours_today:
                foreign_positions.append(token)
            else:
                position_mismatch[str(token)] = [b, i]
        snapshot = {o.tag: o for o in broker_orders}
        missing: list[str] = []
        fills: dict[str, list[int]] = {}
        unresolved: list[str] = []
        for tag, row in by_tag.items():
            snap = snapshot.get(tag)
            if row.state.submission in ("PENDING_SUBMIT", "UNKNOWN"):
                if snap is None:
                    unresolved.append(tag)
                continue
            if snap is None:
                if row.state.submission == "ACKED" and row.state.live:
                    missing.append(tag)
                continue
            if snap.filled_qty != row.state.filled_qty:
                fills[tag] = [snap.filled_qty, row.state.filled_qty]
        ledger = _ledger_breaks(conn, oms.run_id)

        for key, value in (
            ("foreign_orders", foreign_orders),
            ("foreign_positions", foreign_positions),
            ("position_mismatch", position_mismatch),
            ("missing_at_broker", missing),
            ("fill_mismatch", fills),
            ("ledger_mismatch", ledger),
            ("unresolved_orders", unresolved),
        ):
            if value:
                details[key] = value
        recorded = after - before
        if recorded or resolved_tags:
            details["recorded_trades"] = recorded
            details["found_by_tag"] = resolved_tags
        bad = any(
            k in details
            for k in (
                "foreign_orders",
                "foreign_positions",
                "position_mismatch",
                "missing_at_broker",
                "fill_mismatch",
                "ledger_mismatch",
            )
        )
        outcome: Outcome = (
            "MISMATCH" if bad else ("RESOLVED" if recorded or resolved_tags else "CLEAN")
        )
        conn.execute(
            insert(RECONCILIATIONS).values(
                run_id=oms.run_id,
                trigger=trigger,
                outcome=outcome,
                details=details,
                started_at=started,
                finished_at=now(),
            )
        )
        if outcome == "MISMATCH":
            event_with_alert(
                conn,
                "RECONCILIATION_MISMATCH",
                {"trigger": trigger, "mode": mode, "run_id": str(oms.run_id), **details},
                now(),
                severity="CRITICAL",
                body=f"Reconciliation mismatch ({trigger}): {', '.join(sorted(details))}; "
                "entries blocked",
            )
    oms.incidents.reconciliation(clean=outcome == "CLEAN", resolved=oms.incident_resolved)
    return ReconResult(trigger, outcome, details)


__all__ = ["ReconResult", "reconcile"]
