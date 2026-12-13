"""Alert sender: a loop that delivers committed ``alerts_outbox`` rows (FR-14, NFR-05).

It runs beside the trading session and never blocks it: a channel failure is recorded on
the row and retried with exponential backoff; after ``max_attempts`` the row is FAILED and
a log line at ERROR says so. Rows are claimed with ``FOR UPDATE SKIP LOCKED`` and leased for a
minute, so a second sender (for example a later standalone one) does not send the same
alert twice.

Channels:

- ``TelegramChannel``: Bot API ``sendMessage`` to the operator's chat, when
  ``ALGOT_TELEGRAM_BOT_TOKEN`` and ``alerts.telegram_chat_id`` are both set. The token is
  never logged (the log filter redacts it, and errors carry only the HTTP status).
- ``LogChannel``: writes the alert to the log. Used when Telegram is not configured, so
  alerts are still visible in the engine's journal.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

import httpx
from sqlalchemy import Engine, and_, select, update

from algot.alerts.outbox import OUTBOX

log = logging.getLogger(__name__)

TELEGRAM_API = "https://api.telegram.org"
LEASE = timedelta(seconds=60)
SEVERITY_MARK = {"INFO": "i", "WARNING": "!", "CRITICAL": "!!!"}


class ChannelError(Exception):
    """The channel could not deliver the alert; it may work later."""


@dataclass(frozen=True, slots=True)
class OutgoingAlert:
    id: int
    severity: str
    body: str
    attempts: int


class AlertChannel(Protocol):
    name: str

    async def send(self, alert: OutgoingAlert) -> None: ...


class LogChannel:
    name = "log"

    async def send(self, alert: OutgoingAlert) -> None:
        level = logging.CRITICAL if alert.severity == "CRITICAL" else logging.WARNING
        log.log(level, "ALERT %s: %s", alert.severity, alert.body, extra={"alert_id": alert.id})


class TelegramChannel:
    name = "telegram"

    def __init__(
        self,
        bot_token: str,
        chat_id: str,
        *,
        client: httpx.AsyncClient | None = None,
        timeout: float = 10.0,
    ) -> None:
        if not bot_token or not chat_id:
            raise ValueError("Telegram needs a bot token and a chat id")
        self._url = f"{TELEGRAM_API}/bot{bot_token}/sendMessage"
        self._chat_id = chat_id
        self._client = client or httpx.AsyncClient(timeout=timeout)

    async def send(self, alert: OutgoingAlert) -> None:
        text = f"[{SEVERITY_MARK.get(alert.severity, '')} {alert.severity}] AlgoT: {alert.body}"
        try:
            r = await self._client.post(
                self._url, json={"chat_id": self._chat_id, "text": text[:4000]}
            )
        except httpx.HTTPError as exc:
            raise ChannelError(f"telegram unreachable: {type(exc).__name__}") from None
        if r.status_code != 200:
            raise ChannelError(f"telegram answered HTTP {r.status_code}")

    async def aclose(self) -> None:
        await self._client.aclose()


class AlertSender:
    def __init__(
        self,
        db: Engine,
        channel: AlertChannel,
        *,
        now: Callable[[], datetime],
        max_attempts: int = 10,
        backoff_seconds: float = 5,
        max_backoff_seconds: float = 900,
        batch: int = 20,
    ) -> None:
        self.db = db
        self.channel = channel
        self.now = now
        self.max_attempts = max_attempts
        self.backoff = backoff_seconds
        self.max_backoff = max_backoff_seconds
        self.batch = batch

    def _due(self) -> list[OutgoingAlert]:
        with self.db.begin() as conn:
            rows = conn.execute(
                select(OUTBOX.c.id, OUTBOX.c.severity, OUTBOX.c.body, OUTBOX.c.attempts)
                .where(and_(OUTBOX.c.status == "PENDING", OUTBOX.c.next_attempt_at <= self.now()))
                .order_by(OUTBOX.c.next_attempt_at, OUTBOX.c.id)
                .limit(self.batch)
                .with_for_update(skip_locked=True)
            ).all()
            if rows:  # lease the rows so another sender skips them while this one sends
                conn.execute(
                    update(OUTBOX)
                    .where(OUTBOX.c.id.in_([r.id for r in rows]))
                    .values(next_attempt_at=self.now() + LEASE)
                )
            return [OutgoingAlert(r.id, r.severity, r.body, r.attempts) for r in rows]

    def _mark(self, alert: OutgoingAlert, error: str | None) -> None:
        attempts = alert.attempts + 1
        now = self.now()
        if error is None:
            values: dict[str, object] = {"status": "SENT", "attempts": attempts, "sent_at": now}
        else:
            delay = min(self.backoff * 2 ** (attempts - 1), self.max_backoff)
            failed = attempts >= self.max_attempts
            values = {
                "status": "FAILED" if failed else "PENDING",
                "attempts": attempts,
                "last_error": error[:500],
                "next_attempt_at": now + timedelta(seconds=delay),
            }
            if failed:
                log.error("alert %s not sent after %s attempts: %s", alert.id, attempts, error)
        with self.db.begin() as conn:
            conn.execute(
                update(OUTBOX)
                .where(and_(OUTBOX.c.id == alert.id, OUTBOX.c.status == "PENDING"))
                .values(**values)
            )

    async def send_due(self) -> int:
        """Send what is due now. Returns how many were sent."""
        sent = 0
        for alert in await asyncio.to_thread(self._due):
            error: str | None = None
            try:
                await self.channel.send(alert)
            except ChannelError as exc:
                error = str(exc)
            except Exception as exc:  # a broken channel must never stop the engine
                error = f"{type(exc).__name__}"
            await asyncio.to_thread(self._mark, alert, error)
            sent += error is None
        return sent

    async def run(self, poll_seconds: float) -> None:
        """Loop until cancelled. Database errors are logged and retried next poll."""
        while True:
            try:
                await self.send_due()
            except Exception:
                log.exception("alert sender: database error; retrying")
            await asyncio.sleep(poll_seconds)


def channel_from_settings(bot_token: str | None, chat_id: str | None) -> AlertChannel:
    if bot_token and chat_id:
        return TelegramChannel(bot_token, chat_id)
    return LogChannel()


__all__ = [
    "AlertChannel",
    "AlertSender",
    "ChannelError",
    "LogChannel",
    "OutgoingAlert",
    "TelegramChannel",
    "channel_from_settings",
]
