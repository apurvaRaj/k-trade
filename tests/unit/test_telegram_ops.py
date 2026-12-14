"""Pure parts of the Telegram operator: parsing, status text, the polling loop never dies."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import create_engine

from algot.engine.telegram_ops import TelegramError, TelegramOperator, format_status, parse_command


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
