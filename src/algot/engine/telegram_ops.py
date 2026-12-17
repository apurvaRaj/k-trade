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
| ``/login`` | the Kite login link (ADR-0026) |
| ``/login <address>`` | hand the address Zerodha redirected to over for the day's token |
| ``/stopserver [force]`` | stop the EC2 instance (ADR-0028), refused while a position is open |
| ``/help`` | this list |

``/login`` lowers no limit: Raj still logs in by hand on Zerodha's own page (the exchange asks
for a manual login every day). The engine has no API secret, so it only checks the address
holds a ``request_token`` and drops it in ``alerts.kite_login_inbox``; a host unit exchanges
it in the jobs container and reports the outcome by Telegram (``deploy/kite-login-inbox.sh``).
A message that is just the redirect address, without ``/login``, is taken the same way. The
request token is single-use, lasts minutes and is never logged.

``/stopserver`` (ADR-0028) only stops the server, which the 17:00 schedule does every day. The
engine refuses it while any position is not closed (``/flatten`` first; ``force`` does not
override this) and, without ``force``, on a weekday between 09:00 and 15:40 IST. It then drops
a one-line request in ``alerts.server_stop_inbox``; a host unit checks that no backup,
pre-open step or jobs run (a backtest) is busy, says so by Telegram and calls EC2
``StopInstances`` for this instance through the instance role. The engine holds no AWS
permission.

``resume`` and ``unblock`` raise risk and stay on the server's CLI. Messages from any other
chat are ignored, and a message older than ``max_age`` (default 2 minutes, for example one
sent while the server was off) is refused, so a stale ``/kill`` never fires the next morning.
The bot token is never logged: errors carry only the HTTP status.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from datetime import time as dtime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import Engine, func, select

from algot.alerts.sender import TELEGRAM_API
from algot.broker.kite import login_url, parse_request_token
from algot.broker.marketdata import AuthError
from algot.engine.commands import command_status, submit_command
from algot.engine.ops_cli import ops_status
from algot.oms.store import OPEN_POSITION_STATES, POSITIONS

log = logging.getLogger(__name__)

PHONE_COMMANDS = ("kill", "flatten", "pause")
CLI_ONLY = ("resume", "unblock")
HELP = (
    "AlgoT commands:\n"
    "/kill [reason] - exit all positions, no entries today, block the next session\n"
    "/flatten [reason] - exit all positions, pause entries\n"
    "/pause [reason] - no new entries\n"
    "/status - blocks, breakers, recent commands, unsent alerts\n"
    "/login - Kite login link; then send /login <address you land on>\n"
    "/stopserver [force] - stop the server (not while a position is open)\n"
    "resume and unblock are only on the server: algot ops resume|unblock"
)


IST = ZoneInfo("Asia/Kolkata")
# /stopserver without ``force`` is refused on a weekday in this IST window: the session, its
# 15:10 flatten and the end-of-day reconciliation run inside it.
STOP_GUARD_START = dtime(9, 0)
STOP_GUARD_END = dtime(15, 40)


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


def write_login_request(path: Path, request_token: str) -> None:
    """Replace ``path`` atomically with the request token, readable by its owner only."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(request_token + "\n")
    tmp.replace(path)


def in_stop_guard(now: datetime) -> bool:
    """True on a weekday between 09:00 and 15:40 IST, when /stopserver needs ``force``."""
    local = now.astimezone(IST)
    return local.weekday() < 5 and STOP_GUARD_START <= local.time() < STOP_GUARD_END


def count_open_positions(db: Engine) -> int:
    """Positions in any run that are not CLOSED or FLAT (holding shares or entering)."""
    with db.connect() as conn:
        return int(
            conn.execute(
                select(func.count())
                .select_from(POSITIONS)
                .where(POSITIONS.c.state.not_in(OPEN_POSITION_STATES))
            ).scalar_one()
        )


def write_stop_request(path: Path, mode: str, at: datetime) -> None:
    """Replace ``path`` atomically with ``<mode> <iso time>``, readable by its owner only."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(f"{mode} {at.isoformat()}\n")
    tmp.replace(path)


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
        kite_api_key: str | None = None,
        login_inbox: Path | None = None,
        server_stop_inbox: Path | None = None,
        open_positions: Callable[[], int] | None = None,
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
        self.kite_api_key = kite_api_key or None
        self.login_inbox = login_inbox
        self.server_stop_inbox = server_stop_inbox
        self.open_positions = open_positions or (lambda: count_open_positions(db))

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
        text = str(msg.get("text") or "")
        parsed = parse_command(text)
        if parsed is None and "request_token=" in text:
            parsed = ("login", text.strip()[:2000])  # the redirect address pasted on its own
        elif parsed is not None and parsed[0] == "login":
            parsed = ("login", text.strip().partition(" ")[2].strip()[:2000])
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
        elif name == "login":
            await self._login(reason)
        elif name == "stopserver":
            await self._stop_server(reason)
        elif name in PHONE_COMMANDS:
            await self._submit(name, reason)
        elif name in CLI_ONLY:
            await self.reply(f"/{name} raises risk and is only on the server: algot ops {name}")
        else:
            await self.reply(HELP)

    async def _login(self, address: str) -> None:
        if not address:
            if self.kite_api_key is None:
                await self.reply("/login: the engine has no Kite API key; use Kite-Login.cmd.")
                return
            await self.reply(
                "Kite login:\n"
                f"{login_url(self.kite_api_key)}\n\n"
                "1. Open the link and log in on Zerodha's page (password and TOTP).\n"
                "2. The page you land on may not load. That is expected.\n"
                "3. Copy its whole address and send it here within 2 minutes:\n"
                "/login <address>"
            )
            return
        if self.login_inbox is None or not self.login_inbox.parent.is_dir():
            await self.reply(
                "/login is not set up on the server (no login inbox folder); use Kite-Login.cmd."
            )
            return
        try:
            request_token = parse_request_token(address)
        except AuthError:
            await self.reply(
                "/login: no request_token in that address. Send the whole address "
                "of the page Zerodha sent you to after logging in."
            )
            return
        try:
            await asyncio.to_thread(write_login_request, self.login_inbox, request_token)
        except OSError as exc:
            log.error("telegram: could not write the Kite login request: %s", type(exc).__name__)
            await self.reply("/login: could not hand the login to the server; use Kite-Login.cmd.")
            return
        log.warning("telegram: Kite login request received; handed to the host")
        await self.reply("Got it. Logging in to Kite; the result follows in about a minute.")

    async def _stop_server(self, arg: str) -> None:
        force = arg.strip().lower() == "force"
        if arg.strip() and not force:
            await self.reply("/stopserver takes nothing or the word force.")
            return
        if self.server_stop_inbox is None or not self.server_stop_inbox.parent.is_dir():
            await self.reply("/stopserver is not set up on the server; stop it in the EC2 console.")
            return
        try:
            held = await asyncio.to_thread(self.open_positions)
        except Exception as exc:
            log.error("telegram: /stopserver could not count positions: %s", type(exc).__name__)
            await self.reply("/stopserver refused: could not read positions from the database.")
            return
        if held:
            await self.reply(
                f"/stopserver refused: {held} position(s) still open. Send /flatten, wait for "
                "the exits, then /stopserver again. force does not override this."
            )
            return
        now = self.now()
        if not force and in_stop_guard(now):
            await self.reply(
                "/stopserver refused: market hours (weekdays 09:00 to 15:40 IST). "
                "Send /stopserver force to stop anyway."
            )
            return
        try:
            await asyncio.to_thread(
                write_stop_request, self.server_stop_inbox, "force" if force else "normal", now
            )
        except OSError as exc:
            log.error("telegram: could not write the stop request: %s", type(exc).__name__)
            await self.reply("/stopserver: could not hand the request to the server.")
            return
        log.warning("telegram: server stop requested (force=%s); handed to the host", force)
        await self.reply("Stop requested. The server checks backups and jobs, then replies.")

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


__all__ = [
    "HELP",
    "TelegramOperator",
    "count_open_positions",
    "format_status",
    "in_stop_guard",
    "parse_command",
    "write_login_request",
    "write_stop_request",
]
