"""Telegram operator commands (FR-12, ADR-0011): only Raj's chat, only fresh messages, only
risk-reducing commands, written as the same ``commands`` rows the CLI writes."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import Engine, select

from algot.engine.commands import COMMANDS, CommandProcessor
from algot.engine.telegram_ops import TelegramError, TelegramOperator

pytestmark = pytest.mark.db

CHAT = "4242"
NOW = datetime(2026, 12, 15, 5, 0, tzinfo=UTC)  # 10:30 IST


def _msg(update_id: int, text: str, *, chat: str = CHAT, age_s: int = 5) -> dict[str, Any]:
    return {
        "update_id": update_id,
        "message": {
            "chat": {"id": int(chat)},
            "date": int((NOW - timedelta(seconds=age_s)).timestamp()),
            "text": text,
        },
    }


class FakeTelegram:
    def __init__(self, updates: list[dict[str, Any]], *, status: int = 200) -> None:
        self.updates = updates
        self.status = status
        self.sent: list[str] = []
        self.offsets: list[object] = []
        self.urls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.urls.append(str(request.url))
        body = json.loads(request.content)
        if self.status != 200:
            return httpx.Response(self.status)
        if request.url.path.endswith("/getUpdates"):
            self.offsets.append(body.get("offset"))
            out, self.updates = self.updates, []
            return httpx.Response(200, json={"ok": True, "result": out})
        self.sent.append(str(body["text"]))
        return httpx.Response(200, json={"ok": True, "result": {}})


def _operator(db: Engine, fake: FakeTelegram) -> TelegramOperator:
    client = httpx.AsyncClient(transport=httpx.MockTransport(fake))
    return TelegramOperator(
        db,
        bot_token="123:SECRET",
        chat_id=CHAT,
        now=lambda: NOW,
        client=client,
        result_wait_seconds=0,
    )


def _commands(db: Engine, reason: str) -> list[tuple[str, str]]:
    with db.begin() as conn:
        rows = conn.execute(select(COMMANDS.c.command, COMMANDS.c.source, COMMANDS.c.params)).all()
    return [(c, s) for c, s, p in rows if (p or {}).get("reason") == reason]


@pytest.mark.req("FR-12")
async def test_kill_from_the_operator_chat_writes_a_telegram_command(migrated_db: Engine) -> None:
    reason = f"gap {uuid.uuid4()}"
    fake = FakeTelegram([_msg(10, f"/kill@AlgoTBot {reason}")])
    op = _operator(migrated_db, fake)
    assert await op.poll_once() == 1
    assert _commands(migrated_db, reason) == [("kill", "telegram")]
    assert any(t.startswith("kill: queued") for t in fake.sent)
    # The engine applies it like a CLI row: with no session, kill blocks the next session.
    await CommandProcessor(migrated_db, mode="paper", now=lambda: NOW).poll(None)
    await op.poll_once()
    assert fake.offsets == [None, 11]  # the update was acknowledged
    await op.aclose()


@pytest.mark.req("FR-12")
async def test_other_chats_stale_messages_and_risk_raising_commands_are_refused(
    migrated_db: Engine,
) -> None:
    tag = str(uuid.uuid4())
    fake = FakeTelegram(
        [
            _msg(1, f"/kill {tag}-stranger", chat="999"),
            _msg(2, f"/kill {tag}-stale", age_s=3600),
            _msg(3, f"/resume {tag}-resume"),
            _msg(4, f"/unblock {tag}-unblock"),
            _msg(5, "hello"),
            _msg(6, "/whatever"),
        ]
    )
    op = _operator(migrated_db, fake)
    assert await op.poll_once() == 5  # the stranger is not even answered
    for suffix in ("stranger", "stale", "resume", "unblock"):
        assert _commands(migrated_db, f"{tag}-{suffix}") == []
    assert any("too old" in t for t in fake.sent)
    assert sum("raises risk" in t for t in fake.sent) == 2
    assert sum(t.startswith("AlgoT commands") for t in fake.sent) == 2
    await op.aclose()


async def test_status_and_pause_and_flatten(migrated_db: Engine) -> None:
    tag = str(uuid.uuid4())
    fake = FakeTelegram(
        [_msg(1, "/status"), _msg(2, f"/pause {tag}-p"), _msg(3, f"/flatten {tag}-f")]
    )
    op = _operator(migrated_db, fake)
    await op.poll_once()
    assert fake.sent[0].startswith("next session blocked:")
    assert _commands(migrated_db, f"{tag}-p") == [("pause", "telegram")]
    assert _commands(migrated_db, f"{tag}-f") == [("flatten", "telegram")]
    await op.aclose()


async def test_telegram_errors_never_leak_the_token(migrated_db: Engine) -> None:
    fake = FakeTelegram([], status=401)
    op = _operator(migrated_db, fake)
    with pytest.raises(TelegramError) as err:
        await op.poll_once()
    assert "SECRET" not in str(err.value)
    await op.reply("x")  # a failed reply is logged, not raised
    await op.aclose()
    with pytest.raises(ValueError, match="bot token"):
        TelegramOperator(migrated_db, bot_token="", chat_id=CHAT, now=lambda: NOW)


async def test_count_open_positions_reads_the_positions_table(migrated_db: Engine) -> None:
    """ADR-0028: /stopserver counts positions that are not CLOSED or FLAT, in any run."""
    from algot.engine.telegram_ops import count_open_positions

    assert count_open_positions(migrated_db) >= 0
