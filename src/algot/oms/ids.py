"""Deterministic order identity (ADR-0006).

Kite has no idempotency key, so the order tag is the client order id: a retry, restart or
lost response always reproduces the same tag, and an order is found again by its tag.

- Entries hash strategy version, instrument, signal-bar time and leg.
- Every later order of a position hashes the position id, leg and exit sequence.

Tags match the schema's ``^[ST][A-Z2-7]{1,19}$``: ``S`` for strategy runs (paper, live), ``T``
for broker-test runs, then 19 base32 characters of a SHA-256 (95 bits).
"""

from __future__ import annotations

import base64
import hashlib
import uuid
from datetime import datetime

TAG_BODY_LEN = 19


def _tag(prefix: str, key: str) -> str:
    if prefix not in ("S", "T"):
        raise ValueError("tag prefix must be S or T")
    digest = hashlib.sha256(key.encode()).digest()
    return prefix + base64.b32encode(digest).decode()[:TAG_BODY_LEN]


def entry_tag(
    *,
    strategy_version: str,
    instrument_token: int,
    signal_ts: datetime,
    prefix: str = "S",
    salt: str = "",
) -> str:
    """``salt`` is empty for paper and live, so a restart finds the same order. A replay
    passes its run id, so replays of the same day never collide with each other."""
    if signal_ts.tzinfo is None:
        raise ValueError("signal_ts must be timezone-aware")
    key = f"entry|{strategy_version}|{instrument_token}|{signal_ts.isoformat()}|ENTRY"
    if salt:
        key += f"|{salt}"
    return _tag(prefix, key)


def exit_tag(*, position_id: uuid.UUID, leg: str, exit_seq: int, prefix: str = "S") -> str:
    if exit_seq < 0:
        raise ValueError("exit_seq must be non-negative")
    return _tag(prefix, f"exit|{position_id}|{leg}|{exit_seq}")


__all__ = ["TAG_BODY_LEN", "entry_tag", "exit_tag"]
