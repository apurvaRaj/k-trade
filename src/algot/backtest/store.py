"""Research run records in PostgreSQL (runs, config_versions; architecture FR-18).

Trade lists and reports are written as files under ``research.output_dir``; the run row holds
their SHA-256 so a later reader can check them. The holdout is spent once per family: the
partial unique index ``uq_runs_holdout_per_family`` refuses a second holdout run.
"""

from __future__ import annotations

import json
import subprocess
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, insert, select, update
from sqlalchemy.exc import IntegrityError

from algot.backtest.runner import HoldoutError
from algot.persistence.models import ConfigVersion, Run, table_of


def git_sha(repo: Path) -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],  # noqa: S607
            cwd=repo,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def config_version(conn: Connection, config_hash: str, config_text: str) -> uuid.UUID:
    t = table_of(ConfigVersion)
    found = conn.execute(select(t.c.id).where(t.c.config_hash == config_hash)).scalar()
    if found is not None:
        return uuid.UUID(str(found))
    new = conn.execute(
        insert(t).values(config_hash=config_hash, config_text=config_text).returning(t.c.id)
    ).scalar_one()
    return uuid.UUID(str(new))


def start_run(
    conn: Connection,
    *,
    git: str,
    config_version_id: uuid.UUID,
    data_hash: str,
    family: str | None,
    holdout: bool,
    notes: dict[str, Any],
) -> uuid.UUID:
    """Insert the run row (status RUNNING). A second holdout run for a family is refused."""
    t = table_of(Run)
    try:
        with conn.begin_nested():
            rid = conn.execute(
                insert(t)
                .values(
                    mode="backtest",
                    git_sha=git,
                    config_version_id=config_version_id,
                    data_hash=data_hash,
                    strategy_family=family,
                    holdout_used=holdout,
                    notes=json.dumps(notes, sort_keys=True, default=str),
                )
                .returning(t.c.id)
            ).scalar_one()
    except IntegrityError as exc:
        if holdout:
            raise HoldoutError(f"the holdout for family {family!r} has already been spent") from exc
        raise
    return uuid.UUID(str(rid))


def finish_run(conn: Connection, run_id: uuid.UUID, status: str, notes: dict[str, Any]) -> None:
    t = table_of(Run)
    conn.execute(
        update(t)
        .where(t.c.id == run_id)
        .values(
            status=status,
            ended_at=datetime.now(UTC),
            notes=json.dumps(notes, sort_keys=True, default=str),
        )
    )


def holdout_spent(conn: Connection, family: str) -> bool:
    t = table_of(Run)
    q = select(t.c.id).where(t.c.strategy_family == family, t.c.holdout_used.is_(True))
    return conn.execute(q).first() is not None


__all__ = ["config_version", "finish_run", "git_sha", "holdout_spent", "start_run"]
