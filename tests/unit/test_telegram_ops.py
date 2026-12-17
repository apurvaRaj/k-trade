"""Pure parts of the Telegram operator: parsing, status text, the polling loop never dies."""

from __future__ import annotations

import asyncio
import os
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine

from algot.engine.telegram_ops import (
    HELP,
    TelegramError,
    TelegramOperator,
    format_status,
    parse_command,
)


def test_parse_command() -> None:
    assert parse_command("/kill@AlgoTBot  gap down ") == ("kill", "gap down")
    assert parse_command("/STATUS") == ("status", "")
    assert parse_command("kill") is None
    assert parse_command("/") is None
    assert parse_command("/pause " + "x" * 500) == ("pause", "x" * 200)


def test_format_status() -> None:
    status: dict[str, Any] = {
        "next_session_blocked": True,
        "block": {"by": "kill"},
        "last_24h_controls": [
            {"type": "KILL_SWITCH", "at": "2026-12-15T10:30:00+05:30", "reason": "gap"}
        ],
        "recent_commands": [
            {"command": "kill", "status": "DONE", "at": "2026-12-15T10:30:01+05:30"}
        ],
        "last_reconciliation": {
            "trigger": "startup",
            "outcome": "CLEAN",
            "at": "2026-12-15T09:00:00+05:30",
        },
        "unsent_alerts": [{}],
    }
    text = format_status(status)
    assert "next session blocked: YES" in text
    assert "10:30 KILL_SWITCH gap" in text
    assert "cmd kill: DONE" in text
    assert "CLEAN" in text
    assert "unsent alerts: 1" in text


async def test_run_survives_errors_until_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    db = create_engine("postgresql+psycopg://u:p@localhost/never_connected")
    op = TelegramOperator(
        db,
        bot_token="1:x",
        chat_id="1",
        now=lambda: datetime.now(UTC),
        error_backoff_seconds=0,
    )
    calls = 0

    async def flaky() -> int:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise TelegramError("down")
        if calls == 2:
            raise RuntimeError("bug")
        await asyncio.sleep(3600)
        return 0

    monkeypatch.setattr(op, "poll_once", flaky)
    task = asyncio.create_task(op.run())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert calls == 3
    await op.aclose()


# ---------------------------------------------------------------- /login (ADR-0026)

NOW = datetime(2026, 12, 17, 3, 10, tzinfo=UTC)  # 08:40 IST
REDIRECT = (
    "https://example.invalid/kite?action=login&type=login&status=success&request_token=abc123"
)


class LoginBox:
    def __init__(self, inbox: Path | None, *, key: str | None = "kitekey") -> None:
        db = create_engine("postgresql+psycopg://u:p@localhost/never_connected")
        self.op = TelegramOperator(
            db,
            bot_token="1:x",
            chat_id="1",
            now=lambda: NOW,
            kite_api_key=key,
            login_inbox=inbox,
        )
        self.replies: list[str] = []

        async def reply(text: str) -> None:
            self.replies.append(text)

        self.op.reply = reply  # type: ignore[method-assign]

    def send(self, text: str, *, age_s: int = 5) -> list[str]:
        before = len(self.replies)
        msg = {"text": text, "date": int(NOW.timestamp()) - age_s}
        asyncio.run(self.op.handle(msg))
        return self.replies[before:]


@pytest.fixture
def inbox(tmp_path: Path) -> Path:
    (tmp_path / "login-inbox").mkdir()
    return tmp_path / "login-inbox" / "kite-request.txt"


def test_login_without_address_sends_the_kite_link(inbox: Path) -> None:
    box = LoginBox(inbox)
    (text,) = box.send("/login")
    assert "https://kite.zerodha.com/connect/login?v=3&api_key=kitekey" in text
    assert "/login <address>" in text
    assert not inbox.exists()
    (text,) = LoginBox(inbox, key=None).send("/login")
    assert "no Kite API key" in text


def test_login_with_address_drops_only_the_request_token(inbox: Path) -> None:
    box = LoginBox(inbox)
    (text,) = box.send(f"/login@AlgoTBot {REDIRECT}")
    assert "Logging in" in text
    assert inbox.read_text() == "abc123\n"
    if os.name == "posix":
        assert stat.S_IMODE(inbox.stat().st_mode) == 0o600
    assert [p.name for p in inbox.parent.iterdir()] == ["kite-request.txt"]
    inbox.unlink()
    (text,) = box.send(REDIRECT)  # the address alone, without /login
    assert "Logging in" in text
    assert inbox.read_text() == "abc123\n"


def test_login_refuses_bad_stale_or_unconfigured(inbox: Path, tmp_path: Path) -> None:
    box = LoginBox(inbox)
    (text,) = box.send("/login https://example.invalid/?status=success")
    assert "no request_token" in text
    (text,) = box.send(f"/login {REDIRECT}", age_s=600)
    assert "too old" in text
    assert not inbox.exists()
    (text,) = LoginBox(tmp_path / "missing" / "kite-request.txt").send(f"/login {REDIRECT}")
    assert "not set up" in text
    (text,) = LoginBox(None).send(f"/login {REDIRECT}")
    assert "not set up" in text


def test_help_lists_login() -> None:
    assert "/login" in HELP
