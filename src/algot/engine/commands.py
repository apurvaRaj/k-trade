"""Operator commands through the ``commands`` table (FR-12, ADR-0005).

The CLI (and in M5 the API and Telegram) only inserts a row. The engine polls every second,
claims pending rows with ``FOR UPDATE SKIP LOCKED``, applies each, and writes the result and
an audit event (``COMMAND_DONE`` or ``COMMAND_REJECTED``) in the row's transaction.

| Command | In a session | With no session running |
|---|---|---|
| ``kill`` | exit every position, cancel working entries, no entries for the rest of the day, block the next session | block the next session |
| ``flatten`` | exit every position, pause entries | rejected |
| ``pause`` | no new entries; positions keep their stops and exits | rejected |
| ``resume`` | entries again (not after ``kill``); clears a mismatch breaker if the last reconciliation was clean | rejected |
| ``unblock`` | clear a block left by an earlier day (``NEXT_SESSION_UNBLOCKED``) | same |
"""  # noqa: E501

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Literal

from sqlalchemy import Engine, and_, insert, select, update

from algot.clock import IST
from algot.engine.session import BLOCK_EVENT, UNBLOCK_EVENT, CommandRejected, TradingSession
from algot.persistence.events import record_event
from algot.persistence.models import Command, table_of

log = logging.getLogger(__name__)

COMMANDS = table_of(Command)
COMMAND_NAMES = ("kill", "flatten", "pause", "resume", "unblock")
Source = Literal["cli", "api", "telegram"]


@dataclass(frozen=True, slots=True)
class PendingCommand:
    id: uuid.UUID
    command: str
    params: dict[str, Any]
    source: str


def submit_command(
    db: Engine, command: str, params: Mapping[str, Any] | None = None, *, source: Source = "cli"
) -> uuid.UUID:
    if command not in COMMAND_NAMES:
        raise ValueError(f"unknown command {command!r}; expected one of {COMMAND_NAMES}")
    with db.begin() as conn:
        return uuid.UUID(
            str(
                conn.execute(
                    insert(COMMANDS)
                    .values(command=command, params=dict(params or {}), source=source)
                    .returning(COMMANDS.c.id)
                ).scalar_one()
            )
        )


def command_status(db: Engine, command_id: uuid.UUID) -> tuple[str, dict[str, Any] | None]:
    with db.begin() as conn:
        r = conn.execute(
            select(COMMANDS.c.status, COMMANDS.c.result).where(COMMANDS.c.id == command_id)
        ).one()
    return str(r[0]), r[1]


class CommandProcessor:
    def __init__(
        self,
        db: Engine,
        *,
        mode: str,
        now: Callable[[], datetime],
        session_close: time = time(15, 30),
    ) -> None:
        self.db = db
        self.mode = mode
        self.now = now
        self.session_close = session_close

    def _block_day(self) -> date:
        """A block applies to sessions after its day: before today's close, today's session
        is the next one, so the block is dated the day before."""
        local = self.now().astimezone(IST)
        return local.date() - timedelta(days=1 if local.time() < self.session_close else 0)

    def _claim(self) -> list[PendingCommand]:
        with self.db.begin() as conn:
            rows = conn.execute(
                select(COMMANDS.c.id, COMMANDS.c.command, COMMANDS.c.params, COMMANDS.c.source)
                .where(COMMANDS.c.status == "PENDING")
                .order_by(COMMANDS.c.created_at)
                .with_for_update(skip_locked=True)
            ).all()
            if rows:
                conn.execute(
                    update(COMMANDS)
                    .where(COMMANDS.c.id.in_([r.id for r in rows]))
                    .values(status="RUNNING", started_at=self.now())
                )
        return [PendingCommand(r.id, r.command, dict(r.params or {}), r.source) for r in rows]

    def _finish(
        self, cmd: PendingCommand, status: Literal["DONE", "REJECTED", "FAILED"], result: Any
    ) -> None:
        with self.db.begin() as conn:
            conn.execute(
                update(COMMANDS)
                .where(and_(COMMANDS.c.id == cmd.id, COMMANDS.c.status == "RUNNING"))
                .values(status=status, result=result, finished_at=self.now())
            )
            record_event(
                conn,
                f"COMMAND_{status}",
                {
                    "command_id": str(cmd.id),
                    "command": cmd.command,
                    "source": cmd.source,
                    "params": cmd.params,
                    "mode": self.mode,
                    "result": result,
                },
                self.now(),
            )
        log.warning(
            "operator command %s: %s",
            cmd.command,
            status,
            extra={"command_id": str(cmd.id), "result": result},
        )

    async def poll(self, session: TradingSession | None) -> int:
        """Apply every pending command. Returns how many were handled."""
        cmds = self._claim()
        for cmd in cmds:
            try:
                result = await self._apply(cmd, session)
            except CommandRejected as exc:
                self._finish(cmd, "REJECTED", {"reason": str(exc)})
            except Exception as exc:  # a failed command is recorded, never fatal
                log.exception("operator command failed")
                self._finish(cmd, "FAILED", {"error": type(exc).__name__})
            else:
                self._finish(cmd, "DONE", result)
        return len(cmds)

    async def _apply(self, cmd: PendingCommand, session: TradingSession | None) -> dict[str, Any]:
        reason = str(cmd.params.get("reason", ""))[:200]
        if cmd.command == "unblock":
            with self.db.begin() as conn:
                record_event(
                    conn,
                    UNBLOCK_EVENT,
                    {"mode": self.mode, "reason": reason, "command_id": str(cmd.id)},
                    self.now(),
                )
            out: dict[str, Any] = {"unblocked": self.mode}
            if session is not None:
                out.update(await session.command("unblock", cmd.params))
            return out
        if session is not None:
            return await session.command(cmd.command, cmd.params)
        if cmd.command == "kill":
            with self.db.begin() as conn:
                record_event(
                    conn,
                    BLOCK_EVENT,
                    {
                        "mode": self.mode,
                        "day": self._block_day().isoformat(),
                        "by": "kill",
                        "reason": reason,
                    },
                    self.now(),
                )
            return {"session": None, "next_session_blocked": True}
        raise CommandRejected(f"no trading session is running; {cmd.command} has nothing to act on")


__all__ = [
    "COMMAND_NAMES",
    "CommandProcessor",
    "PendingCommand",
    "command_status",
    "submit_command",
]
