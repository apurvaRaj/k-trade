"""Best-effort audit events: a failed audit write is logged and never stops trading.

Everything the exit logic decides (price chosen, incident opened or closed) is recorded in
the append-only ``events`` table for audit. The write runs in its own short transaction, so a
database error or lock wait here cannot roll back or delay an order transaction, and the
caller never sees an exception (the trading path comes first, rule 11 and NFR-01).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any

from sqlalchemy import Engine

from algot.alerts.outbox import Severity, event_with_alert
from algot.persistence.events import record_event

log = logging.getLogger(__name__)


def audit(
    db: Engine,
    type_: str,
    payload: dict[str, Any],
    now: Callable[[], datetime],
    *,
    severity: Severity | None = None,
    body: str | None = None,
) -> int | None:
    """Write one event (with an alert when ``severity`` and ``body`` are given).

    Returns the event id, or None when the write failed.
    """
    try:
        with db.begin() as conn:
            if severity is not None and body is not None:
                return event_with_alert(conn, type_, payload, now(), severity=severity, body=body)
            return record_event(conn, type_, payload, now())
    except Exception:
        log.exception("audit write failed", extra={"event_type": type_})
        return None


__all__ = ["audit"]
