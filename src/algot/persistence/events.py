"""Append-only domain events (the ``events`` table)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import Connection, insert

from algot.persistence.models import Event


def record_event(
    conn: Connection, type_: str, payload: dict[str, Any], occurred_at: datetime
) -> int:
    """Insert one event and return its id. Payload must be JSON-serialisable."""
    return int(
        conn.execute(
            insert(Event)
            .values(type=type_, payload=payload, occurred_at=occurred_at)
            .returning(Event.id)
        ).scalar_one()
    )
