"""Writing alerts: one ``events`` row (the cause) and one ``alerts_outbox`` row, in the
caller's transaction (ADR-0005). If the transaction rolls back, the alert never exists, so
an alert is only ever sent for something that was committed."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from sqlalchemy import Connection, insert

from algot.persistence.events import record_event
from algot.persistence.models import AlertOutbox, table_of

Severity = Literal["INFO", "WARNING", "CRITICAL"]
OUTBOX = table_of(AlertOutbox)


def enqueue_alert(conn: Connection, *, event_id: int | None, severity: Severity, body: str) -> int:
    """Queue an alert for an event already written in this transaction. Returns its id."""
    return int(
        conn.execute(
            insert(OUTBOX)
            .values(event_id=event_id, severity=severity, body=body)
            .returning(OUTBOX.c.id)
        ).scalar_one()
    )


def event_with_alert(
    conn: Connection,
    type_: str,
    payload: dict[str, Any],
    occurred_at: datetime,
    *,
    severity: Severity,
    body: str,
) -> int:
    """Record an event and its alert together. Returns the event id."""
    event_id = record_event(conn, type_, payload, occurred_at)
    enqueue_alert(conn, event_id=event_id, severity=severity, body=body)
    return event_id


__all__ = ["OUTBOX", "Severity", "enqueue_alert", "event_with_alert"]
