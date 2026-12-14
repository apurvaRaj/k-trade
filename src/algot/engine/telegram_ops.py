"""Operator commands from Telegram (FR-12, ADR-0011): long polling, Raj's chat id only.

The bot reads ``getUpdates`` and turns a few commands into ``commands`` rows with source
``telegram``: the same rows ``algot ops`` writes, applied by the same ``CommandProcessor``
in the same session code, so paper and live behave the same (CLAUDE.md rule 11). Nothing
here calls the broker; a ``kill`` or ``flatten`` row makes the session exit positions
through the OMS exactly as the CLI does.

Only commands that **reduce** risk are accepted from a phone:

| Telegram | Effect |
|---|---|
| ``/kill [reason]`` | ``kill``: exit everything, no entries today, block the next session |
| ``/flatten [reason]`` | ``flatten``: exit everything, pause entries |
| ``/pause [reason]`` | ``pause``: no new entries |
| ``/status`` | blocks, breakers, recent commands and unsent alerts |
| ``/help`` | this list |

``resume`` and ``unblock`` raise risk and stay on the server's CLI. Messages from any other
chat are ignored, and a message older than ``max_age`` (default 2 minutes, for example one
sent while the server was off) is refused, so a stale ``/kill`` never fires the next morning.
The bot token is never logged: errors carry only the HTTP status.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import Engine

from algot.alerts.sender import TELEGRAM_API
from algot.engine.commands import command_status, submit_command
from algot.engine.ops_cli import ops_status

log = logging.getLogger(__name__)

PHONE_COMMANDS = ("kill", "flatten", "pause")
CLI_ONLY = ("resume", "unblock")
HELP = (
    "AlgoT commands:\n"
    "/kill [reason] - exit all positions, no entries today, block the next session\n"
    "/flatten [reason] - exit all positions, pause entries\n"
    "/pause [reason] - no new entries\n"
    "/status - blocks, breakers, recent commands, unsent alerts\n"
    "resume and unblock are only on the server: algot ops resume|unblock"
)


class TelegramError(Exception):
    """Telegram could not be reached or refused the call."""


def parse_command(text: str) -> tuple[str, str] | None:
    """``"/kill@AlgoTBot  gap down"`` -> ``("kill", "gap down")``; None if not a command."""
    text = text.strip()
    if not text.startswith("/"):
        return None
    head, _, rest = text.partition(" ")
    name = head[1:].split("@", 1)[0].lower()
    return (name, rest.strip()[:200]) if name else None


def format_status(status: dict[str, Any]) -> str:
    lines = [f"next session blocked: {'YES' if status['next_session_blocked'] else 'no'}"]
    if status.get("block"):
        lines.append(f"block: {status['block']}")
    for c in status["last_24h_controls"][-5:]:
        lines.append(f"{c['at'][11:16]} {c['type']} {c.get('breaker') or c.get('reason') or ''}")
    for c in status["recent_commands"][:3]:
        lines.append(f"cmd {c['command']}: {c['status']} at {c['at'][11:16]}")
    rec = status.get("last_reconciliation")
    if rec:
        lines.append(f"last reconciliation: {rec['outcome']} ({rec['trigger']}, {rec['at'][:16]})")
    unsent = status["unsent_alerts"]
    lines.append(f"unsent alerts: {len(unsent)}")
    return "\n".join(lines)


class TelegramOperator:
    def __init__(
        self,
        db: Engine,
        *,
        bot_token: str,
        chat_id: str,
        now: Callable[[], datetime],
        client: httpx.AsyncClient | None = None,
        max_age: timedelta = timedelta(minutes=2),
        poll_timeout: int = 25,
        result_wait_seconds: float = 10,
        error_backoff_seconds: float = 30,
    ) -> None:
        if not bot_token or not chat_id:
            raise ValueError("Telegram commands need a bot token and a chat id")
        self.db = db
        self._base = f"{TELEGRAM_API}/bot{bot_token}"
        self.chat_id = str(chat_id)
        self.now = now
        self._client = client or httpx.AsyncClient(timeout=poll_timeout + 10)
        self.max_age = max_age
        self.poll_timeout = poll_timeout
        self.result_wait = result_wait_seconds
        self.error_backoff = error_backoff_seconds
        self.offset: int | None = None

    async def _call(self, method: str, payload: dict[str, Any]) -> Any:
        try:
            r = await self._client.post(f"{self._base}/{method}", json=payload)
        except httpx.HTTPError as exc:
            raise TelegramError(f"telegram unreachable: {type(exc).__name__}") from None
        if r.status_code != 200:
            raise TelegramError(f"telegram {method} answered HTTP {r.status_code}")
        body = r.json()
        if not body.get("ok"):
            raise TelegramError(f"telegram {method} not ok")
        return body.get("result")

    async def reply(self, text: str) -> None:
        try:
            await self._call("sendMessage", {"chat_id": self.chat_id, "text": text[:4000]})
        except TelegramError as exc:
            log.warning("telegram reply not sent: %s", exc)

    async def poll_once(self) -> int:
        """One ``getUpdates`` long poll; handles what arrived. Returns messages handled."""
        payload: dict[str, Any] = {"timeout": self.poll_timeout, "allowed_updates": ["message"]}
        if self.offset is not None:
            payload["offset"] = self.offset
        updates = await self._call("getUpdates", payload)
        handled = 0
        for upd in updates or []:
            self.offset = int(upd["update_id"]) + 1  # acknowledged on the next call
            msg = upd.get("message") or {}
            if str((msg.get("chat") or {}).get("id")) != self.chat_id:
                log.warning("telegram: ignored a message from another chat")
                continue
            handled += 1
            await self.handle(msg)
        return handled

    async def handle(self, msg: dict[str, Any]) -> None:
        parsed = parse_command(str(msg.get("text") or ""))
        if parsed is None:
            await self.reply(HELP)
            return
        name, reason = parsed
        sent = datetime.fromtimestamp(int(msg.get("date", 0)), tz=self.now().tzinfo)
        if self.now() - sent > self.max_age:
            await self.reply(f"/{name} ignored: sent {sent:%d %b %H:%M}, too old. Send it again.")
            return
        if name == "status":
            status = await asyncio.to_thread(ops_status, self.db)
            await self.reply(format_status(status))
        elif name in PHONE_COMMANDS:
            await self._submit(name, reason)
        elif name in CLI_ONLY:
            await self.reply(f"/{name} raises risk and is only on the server: algot ops {name}")
        else:
            await self.reply(HELP)

    async def _submit(self, name: str, reason: str) -> None:
        params = {"reason": reason or f"telegram /{name}"}
        cid = await asyncio.to_thread(submit_command, self.db, name, params, source="telegram")
        log.warning("telegram: operator command %s queued", name, extra={"command_id": str(cid)})
        await self.reply(f"{name}: queued ({str(cid)[:8]}), waiting for the engine...")
        status, result = await self._wait(cid)
        await self.reply(f"{name}: {status} {result or ''}".strip())

    async def _wait(self, cid: uuid.UUID) -> tuple[str, dict[str, Any] | None]:
        deadline = time.monotonic() + self.result_wait
        status, result = await asyncio.to_thread(command_status, self.db, cid)
        while status in ("PENDING", "RUNNING") and time.monotonic() < deadline:
            await asyncio.sleep(0.5)
            status, result = await asyncio.to_thread(command_status, self.db, cid)
        return status, result

    async def run(self) -> None:
        """Poll until cancelled. A Telegram or database error never stops the engine."""
        while True:
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except TelegramError as exc:
                log.warning("telegram commands: %s; retrying", exc)
                await asyncio.sleep(self.error_backoff)
            except Exception:
                log.exception("telegram commands: unexpected error; retrying")
                await asyncio.sleep(self.error_backoff)

    async def aclose(self) -> None:
        await self._client.aclose()


__all__ = ["HELP", "TelegramOperator", "format_status", "parse_command"]
