"""Incidents: REVERSED, STOP_UNKNOWN and DUAL_EXIT_RISK positions (A-DUAL-EXIT, A-INCIDENT).

An incident opens when a position reaches one of those states. While one is open, entries are
refused (``incident_open``), the corrective order is sized from the broker's net quantity for
the instrument, not from our own books (which are what is in doubt), and the incident closes
only after two clean reconciliations at least five seconds apart with the position resolved.

Incidents are kept as append-only ``events`` (``INCIDENT_OPENED``, ``INCIDENT_RECON``,
``INCIDENT_CLOSED``), so a restart mid-incident rebuilds them (no new table). Audit writes are
best effort (``oms.audit``): the in-memory book is what trading acts on, so a failed write is
logged and never blocks an order.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import Engine, select

from algot.oms.audit import audit
from algot.persistence.models import Event, table_of

log = logging.getLogger(__name__)

INCIDENT_STATES = ("REVERSED", "STOP_UNKNOWN", "DUAL_EXIT_RISK")
REQUIRED_CLEAN_RECONCILIATIONS = 2
MIN_RECONCILIATION_GAP = timedelta(seconds=5)
MAX_EXCESS_ATTEMPTS = 3  # excess-flatten orders per position before the operator is called
OPENED = "INCIDENT_OPENED"
RECON = "INCIDENT_RECON"
CLOSED = "INCIDENT_CLOSED"
EVENTS = table_of(Event)


@dataclass(frozen=True, slots=True)
class Closure:
    clean: int = 0
    last_clean_at: datetime | None = None

    @property
    def closed(self) -> bool:
        return self.clean >= REQUIRED_CLEAN_RECONCILIATIONS


def advance_closure(
    c: Closure,
    *,
    clean: bool,
    now: datetime,
    min_gap: timedelta = MIN_RECONCILIATION_GAP,
) -> Closure:
    """One reconciliation result. A dirty one starts over; a clean one counts only when it is
    at least ``min_gap`` after the previous clean one (an early one changes nothing)."""
    if not clean:
        return Closure()
    if c.clean == 0 or c.last_clean_at is None:
        return Closure(1, now)
    if now - c.last_clean_at < min_gap:
        return c
    return Closure(c.clean + 1, now)


def excess_order(
    *, intended_long: bool, broker_net: int
) -> tuple[Literal["BUY", "SELL"], int] | None:
    """The order that undoes a reversal, sized from the broker's net quantity.

    A long position whose broker net is negative is short by that much: buy it back. None
    when the broker is flat or still on the intended side (nothing to undo).
    """
    if intended_long and broker_net < 0:
        return "BUY", -broker_net
    if not intended_long and broker_net > 0:
        return "SELL", broker_net
    return None


def remainder_qty(*, intended_long: bool, broker_net: int) -> int:
    """Quantity still to exit on the intended side according to the broker (0 when none)."""
    held = broker_net if intended_long else -broker_net
    return max(held, 0)


@dataclass(slots=True)
class Incident:
    id: str
    position_id: uuid.UUID
    kind: str
    opened_at: datetime
    closure: Closure


class IncidentBook:
    def __init__(self, db: Engine, run_id: uuid.UUID, now: Callable[[], datetime]) -> None:
        self.db = db
        self.run_id = run_id
        self.now = now
        self._open: dict[str, Incident] = {}
        self._loaded = False

    # ---------------------------------------------------------------- restart

    def load(self) -> None:
        """Rebuild the open incidents from the event log (restart mid-incident)."""
        self._loaded = True
        with self.db.begin() as conn:
            rows = conn.execute(
                select(EVENTS.c.type, EVENTS.c.payload, EVENTS.c.occurred_at)
                .where(
                    EVENTS.c.type.in_((OPENED, RECON, CLOSED)),
                    EVENTS.c.payload["run_id"].as_string() == str(self.run_id),
                )
                .order_by(EVENTS.c.id)
            ).all()
        open_: dict[str, Incident] = {}
        for type_, payload, at in rows:
            iid = str(payload["incident_id"])
            if type_ == OPENED:
                open_[iid] = Incident(
                    iid, uuid.UUID(payload["position_id"]), str(payload["kind"]), at, Closure()
                )
            elif type_ == RECON and iid in open_:
                inc = open_[iid]
                inc.closure = (
                    Closure(int(payload["clean_count"]), at) if payload["clean"] else Closure()
                )
            elif type_ == CLOSED:
                open_.pop(iid, None)
        self._open = open_

    def _ensure(self) -> None:
        if not self._loaded:
            self.load()

    # ---------------------------------------------------------------- queries

    def open_ids(self) -> list[str]:
        self._ensure()
        return sorted(self._open)

    def for_position(self, position_id: uuid.UUID) -> Incident | None:
        self._ensure()
        return next((i for i in self._open.values() if i.position_id == position_id), None)

    def has_open(self) -> bool:
        self._ensure()
        return bool(self._open)

    # ---------------------------------------------------------------- changes

    def open(self, position_id: uuid.UUID, kind: str, details: dict[str, Any]) -> Incident:
        """Open an incident for a position, or return the one already open for it."""
        self._ensure()
        existing = self.for_position(position_id)
        if existing is not None:
            return existing
        inc = Incident(uuid.uuid4().hex, position_id, kind, self.now(), Closure())
        self._open[inc.id] = inc
        audit(
            self.db,
            OPENED,
            {
                "incident_id": inc.id,
                "run_id": str(self.run_id),
                "position_id": str(position_id),
                "kind": kind,
                **details,
            },
            self.now,
            severity="CRITICAL",
            body=f"Incident {kind} on position {position_id}; entries blocked until two clean "
            "reconciliations 5 s apart",
        )
        log.critical("incident opened", extra={"kind": kind, "position_id": str(position_id)})
        return inc

    def record_action(self, position_id: uuid.UUID, action: str, details: dict[str, Any]) -> None:
        inc = self.for_position(position_id)
        audit(
            self.db,
            "INCIDENT_ACTION",
            {
                "run_id": str(self.run_id),
                "incident_id": None if inc is None else inc.id,
                "position_id": str(position_id),
                "action": action,
                "seconds_since_opened": None
                if inc is None
                else (self.now() - inc.opened_at).total_seconds(),
                **details,
            },
            self.now,
        )

    def reconciliation(self, *, clean: bool, resolved: Callable[[uuid.UUID], bool]) -> list[str]:
        """Feed one reconciliation result. Returns the ids of incidents it closed."""
        self._ensure()
        closed: list[str] = []
        now = self.now()
        for inc in list(self._open.values()):
            ok = clean and resolved(inc.position_id)
            inc.closure = advance_closure(inc.closure, clean=ok, now=now)
            audit(
                self.db,
                RECON,
                {
                    "incident_id": inc.id,
                    "run_id": str(self.run_id),
                    "clean": ok,
                    "clean_count": inc.closure.clean,
                },
                self.now,
            )
            if inc.closure.closed:
                del self._open[inc.id]
                closed.append(inc.id)
                audit(
                    self.db,
                    CLOSED,
                    {
                        "incident_id": inc.id,
                        "run_id": str(self.run_id),
                        "position_id": str(inc.position_id),
                        "kind": inc.kind,
                    },
                    self.now,
                    severity="INFO",
                    body=f"Incident {inc.kind} on position {inc.position_id} closed",
                )
        return closed


__all__ = [
    "INCIDENT_STATES",
    "MAX_EXCESS_ATTEMPTS",
    "Closure",
    "Incident",
    "IncidentBook",
    "advance_closure",
    "excess_order",
    "remainder_qty",
]
