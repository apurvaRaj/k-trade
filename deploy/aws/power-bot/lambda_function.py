"""AlgoT power bot: start the EC2 server from Telegram while it is off (ADR-0028).

An AWS Lambda behind a Lambda function URL, set as the Telegram webhook of a **second** bot
(the engine's bot polls ``getUpdates`` on the server, and a bot with a webhook cannot be
polled). It runs outside the server, so it answers while the server is off.

| Command | Effect |
|---|---|
| ``/startserver`` | EC2 ``StartInstances`` on the one instance in ``INSTANCE_ID`` |
| ``/server`` | the instance's state |
| anything else | the list of commands |

``/start``, which Telegram sends when a chat is first opened, only shows the list.

Stopping stays on the engine's bot (``/stopserver``): only the engine knows whether a position
is open, so this function has no ``ec2:StopInstances`` permission.

Checks, in order: the ``X-Telegram-Bot-Api-Secret-Token`` header equals ``WEBHOOK_SECRET``
(else HTTP 403 and nothing else); the message comes from ``ALLOWED_CHAT_ID`` (else ignored,
no answer); it is under 2 minutes old (Telegram retries a failed delivery, and a stale
``/startserver`` should not start the server hours later). The answer goes back in the webhook
response (Telegram's "reply in the webhook" form), so the function holds no bot token and
makes no outbound call except to EC2.

Environment: ``INSTANCE_ID``, ``ALLOWED_CHAT_ID``, ``WEBHOOK_SECRET``. Standard library and
the boto3 that the Lambda Python runtime ships; nothing to package. Pure logic is in
``handle_update`` so tests need neither AWS nor Telegram.
"""

from __future__ import annotations

import base64
import hmac
import json
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Protocol
from zoneinfo import ZoneInfo

MAX_AGE_S = 120
IST = ZoneInfo("Asia/Kolkata")
HELP = (
    "AlgoT power bot:\n"
    "/startserver - start the server\n"
    "/server - is it running?\n"
    "Stop it with /stopserver on the AlgoT bot (refused while a position is open)."
)


class Ec2(Protocol):
    def start_instances(self, *, InstanceIds: list[str]) -> dict[str, Any]: ...
    def describe_instances(self, *, InstanceIds: list[str]) -> dict[str, Any]: ...


def parse_command(text: str) -> str | None:
    """``"/startserver@AlgoTPowerBot"`` -> ``"startserver"``; None if not a command."""
    text = text.strip()
    if not text.startswith("/"):
        return None
    return text[1:].split(maxsplit=1)[0].split("@", 1)[0].lower() if len(text) > 1 else None


def instance_state(ec2: Ec2, instance_id: str) -> str:
    out = ec2.describe_instances(InstanceIds=[instance_id])
    return str(out["Reservations"][0]["Instances"][0]["State"]["Name"])


def _ist(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=UTC).astimezone(IST).strftime("%H:%M")


def handle_update(
    update: dict[str, Any],
    *,
    ec2: Ec2,
    instance_id: str,
    allowed_chat_id: str,
    now: float,
) -> str | None:
    """The reply text for one Telegram update, or None to stay silent."""
    msg = update.get("message") or {}
    if str((msg.get("chat") or {}).get("id")) != str(allowed_chat_id):
        return None
    name = parse_command(str(msg.get("text") or ""))
    if name not in ("startserver", "server"):
        return HELP
    sent = float(msg.get("date") or 0)
    if now - sent > MAX_AGE_S:
        return f"/{name} ignored: sent at {_ist(sent)} IST, too old. Send it again."
    try:
        state = instance_state(ec2, instance_id)
        if name == "server":
            return f"Server is {state} ({_ist(now)} IST)."
        if state == "running":
            return "Server is already running."
        if state in ("stopping", "pending"):
            return f"Server is {state}. Send /startserver again once it has stopped."
        if state != "stopped":
            return f"Server is {state}; not starting it. Check the EC2 console."
        out = ec2.start_instances(InstanceIds=[instance_id])
        new = out["StartingInstances"][0]["CurrentState"]["Name"]
    except Exception as exc:  # an AWS error is answered, never retried by Telegram
        return f"EC2 refused: {type(exc).__name__}. Check the function's log and permissions."
    return (
        f"Starting the server ({new}). It takes about 2 minutes; the engine and database start "
        "by themselves. The weekday 17:00 schedule still stops it; at other times stop it with "
        "/stopserver on the AlgoT bot when you are done."
    )


def _header(event: dict[str, Any], name: str) -> str:
    headers = {str(k).lower(): str(v) for k, v in (event.get("headers") or {}).items()}
    return headers.get(name.lower(), "")


def _response(status: int, body: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body or {}),
    }


def respond(
    event: dict[str, Any],
    *,
    env: dict[str, str],
    ec2_factory: Callable[[], Ec2],
    now: float,
) -> dict[str, Any]:
    secret = env.get("WEBHOOK_SECRET", "")
    if not secret or not hmac.compare_digest(
        _header(event, "X-Telegram-Bot-Api-Secret-Token").encode(), secret.encode()
    ):
        return _response(403)
    raw = event.get("body") or "{}"
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode("utf-8")
    try:
        update = json.loads(raw)
    except ValueError:
        return _response(200)  # nothing Telegram should retry
    reply = handle_update(
        update,
        ec2=ec2_factory(),
        instance_id=env["INSTANCE_ID"],
        allowed_chat_id=env["ALLOWED_CHAT_ID"],
        now=now,
    )
    if reply is None:
        return _response(200)
    chat_id = update["message"]["chat"]["id"]
    return _response(200, {"method": "sendMessage", "chat_id": chat_id, "text": reply})


def _ec2() -> Ec2:  # pragma: no cover - only in AWS
    import boto3  # type: ignore[import-not-found]

    client: Ec2 = boto3.client("ec2")
    return client


def lambda_handler(event: dict[str, Any], context: object) -> dict[str, Any]:  # pragma: no cover
    return respond(event, env=dict(os.environ), ec2_factory=_ec2, now=time.time())
