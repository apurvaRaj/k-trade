"""Audit writes for the trading day (CLAUDE.md hard rule 11: everything is recorded).

Every function here swallows its own failures after logging them: an audit write must never
block or crash trading. A missing record is itself visible (the day has no snapshot row).
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import Engine, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from algot.persistence.events import record_event
from algot.persistence.models import (
    UniverseMember,
    UniverseSnapshot,
    table_of,
)

if TYPE_CHECKING:
    import uuid

    from algot.backtest.universe import DayUniverse

log = logging.getLogger(__name__)


def member_values(m: Any) -> dict[str, Any]:
    """One universe member's filter evidence and day context, JSON-serialisable."""
    c = m.ctx
    return {
        "symbol": c.symbol,
        "bucket": getattr(m.bucket, "value", str(m.bucket)),
        "mdtv": m.mdtv,
        "prev_close": c.prev_close,
        "atr": c.atr,
        "atr_pct": c.atr / c.prev_close if c.prev_close else None,
        "tick_paise": c.tick_paise,
        "band_low": c.band_low,
        "band_high": c.band_high,
        "short_eligible": c.short_eligible,
        "rvol_baseline": c.rvol_baseline is not None,
        "session_bars": m.session_bars,
        "labels": {k: getattr(v, "value", str(v)) for k, v in m.labels.items()},
    }


def save_universe(
    db: Engine,
    universe: DayUniverse,
    *,
    mode: str,
    run_id: uuid.UUID | None,
    config_version_id: uuid.UUID,
    now: datetime,
) -> uuid.UUID | None:
    """Store the day's universe: a snapshot with each member's context, and a
    UNIVERSE_EXCLUSIONS event with every excluded instrument and its reason.

    The event is written on every start (so a refused empty start and a later full restart
    both show), with the member tokens and the run. The snapshot of a (day, config) is
    created once; a later start fills in the members if the stored snapshot has none."""
    try:
        snap = table_of(UniverseSnapshot)
        with db.begin() as conn:
            sid = conn.execute(
                pg_insert(snap)
                .values(trade_date=universe.day, config_version_id=config_version_id)
                .on_conflict_do_nothing(index_elements=["trade_date", "config_version_id"])
                .returning(snap.c.id)
            ).scalar_one_or_none()
            if sid is None:
                sid = conn.execute(
                    select(snap.c.id).where(
                        snap.c.trade_date == universe.day,
                        snap.c.config_version_id == config_version_id,
                    )
                ).scalar_one()
            have = conn.execute(
                select(UniverseMember.snapshot_id).where(UniverseMember.snapshot_id == sid).limit(1)
            ).first()
            if universe.members and have is None:
                conn.execute(
                    insert(UniverseMember),
                    [
                        {
                            "snapshot_id": sid,
                            "instrument_token": t,
                            "filter_values": member_values(m),
                        }
                        for t, m in sorted(universe.members.items())
                    ],
                )
            record_event(
                conn,
                "UNIVERSE_EXCLUSIONS",
                {
                    "day": universe.day.isoformat(),
                    "mode": mode,
                    "run_id": str(run_id) if run_id else None,
                    "snapshot_id": str(sid),
                    "members": sorted(universe.members),
                    "excluded": len(universe.excluded_by_token),
                    "reason_counts": dict(universe.excluded),
                    "instruments": {
                        str(t): r for t, r in sorted(universe.excluded_by_token.items())
                    },
                },
                now,
            )
            return sid  # type: ignore[no-any-return]
    except Exception:
        log.exception("audit: could not save the universe snapshot")
        return None


def save_broker_login(
    db: Engine,
    *,
    day: date,
    source: str,
    token_file_mtime: datetime | None,
    expires_at: datetime,
    now: datetime,
) -> None:
    """Record (as a BROKER_LOGIN event) that a broker login was used today: when, from where,
    when the token file was written, when it expires. Never the token. The table
    broker_sessions needs an encrypted token (M4), so it is not used for this."""
    try:
        with db.begin() as conn:
            record_event(
                conn,
                "BROKER_LOGIN",
                {
                    "day": day.isoformat(),
                    "source": source,
                    "token_file_mtime": token_file_mtime.isoformat() if token_file_mtime else None,
                    "expires_at": expires_at.isoformat(),
                },
                now,
            )
    except Exception:
        log.exception("audit: could not record the broker login")


def record_event_safely(
    db: Engine, type_: str, payload: dict[str, Any], occurred_at: datetime
) -> None:
    try:
        with db.begin() as conn:
            record_event(conn, type_, payload, occurred_at)
    except Exception:
        log.exception("audit: could not record event %s", type_)


__all__ = ["member_values", "record_event_safely", "save_broker_login", "save_universe"]
