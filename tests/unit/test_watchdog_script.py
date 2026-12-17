"""deploy/watchdog.sh and deploy/notify.sh: host-side alerts the engine cannot send itself."""

from __future__ import annotations

import os
import subprocess
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[2]
WATCHDOG = ROOT / "deploy" / "watchdog.sh"
NOTIFY = ROOT / "deploy" / "notify.sh"
IST = ZoneInfo("Asia/Kolkata")

FAKE_DOCKER = """#!/usr/bin/env bash
# stand-in for `docker inspect -f ... algot-engine-1`
[[ "$1" == inspect ]] && { cat "$FAKE_DOCKER_STATE" 2>/dev/null || exit 1; }
"""
FAKE_NOTIFY = """#!/usr/bin/env bash
echo "$1|$2" >>"$NOTIFY_LOG"
"""


def _epoch(hh: int, mm: int) -> int:
    return int(datetime(2026, 12, 15, hh, mm, tzinfo=IST).timestamp())


class Box:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.host = tmp / "host"
        for d in ("logs", "kite", "backups"):
            (self.host / d).mkdir(parents=True)
        self.bindir = tmp / "bin"
        self.bindir.mkdir()
        for name, body in (("docker", FAKE_DOCKER), ("notify", FAKE_NOTIFY)):
            f = self.bindir / name
            f.write_text(body)
            f.chmod(0o755)
        self.log = tmp / "notify.log"
        self.docker_state = tmp / "docker-state"
        self.engine("running", 0)

    def engine(self, status: str, restarts: int) -> None:
        self.docker_state.write_text(f"{status} {restarts}\n")

    def touch(self, path: Path, at: int) -> None:
        path.write_text("x")
        os.utime(path, (at, at))

    def run(self, at: int, **extra: str) -> list[str]:
        before = self.log.read_text().splitlines() if self.log.exists() else []
        env = {
            **os.environ,
            "PATH": f"{self.bindir}:{os.environ['PATH']}",
            "ALGOT_HOST_DIR": str(self.host),
            "ALGOT_WATCHDOG_STATE": str(self.tmp / "state"),
            "ALGOT_NOTIFY": str(self.bindir / "notify"),
            "ALGOT_WATCHDOG_NOW": str(at),
            "ALGOT_WATCHDOG_TRADING_DAY": "1",
            "ALGOT_WATCHDOG_MIN_FREE_GB": "0",
            "ALGOT_WATCHDOG_CRIT_FREE_GB": "0",
            "NOTIFY_LOG": str(self.log),
            "FAKE_DOCKER_STATE": str(self.docker_state),
            **extra,
        }
        res = subprocess.run(  # noqa: S603
            [str(WATCHDOG)], env=env, capture_output=True, text=True, check=False
        )
        assert res.returncode == 0, res.stderr
        after = self.log.read_text().splitlines() if self.log.exists() else []
        return after[len(before) :]


@pytest.fixture
def box(tmp_path: Path) -> Box:
    return Box(tmp_path)


def test_healthy_morning_sends_one_ready_message(box: Box) -> None:
    box.touch(box.host / "kite" / "kite-token.env", _epoch(8, 40))
    box.touch(box.host / "logs" / "engine.log", _epoch(8, 51))
    assert box.run(_epoch(8, 45)) == []  # before the deadline: nothing to say
    box.touch(box.host / "logs" / "engine.log", _epoch(8, 52))
    sent = box.run(_epoch(8, 52))
    assert len(sent) == 1
    assert sent[0].startswith("INFO|Ready: engine running, Kite login 08:40")
    box.touch(box.host / "logs" / "engine.log", _epoch(8, 57))
    assert box.run(_epoch(8, 57)) == []  # only once a day


def test_morning_login_prompt_sends_the_link_once_before_the_deadline(box: Box) -> None:
    (box.host / "kite-api-key.env").write_text("ALGOT_KITE_API_KEY=abc123\n")
    box.touch(box.host / "kite" / "kite-token.env", _epoch(8, 40) - 86400)  # yesterday's
    box.touch(box.host / "logs" / "engine.log", _epoch(8, 40))
    sent = box.run(_epoch(8, 40))
    assert len(sent) == 1
    assert sent[0].startswith("INFO|Kite login for today: ")
    assert "https://kite.zerodha.com/connect/login?v=3&api_key=abc123" in sent[0]
    box.touch(box.host / "logs" / "engine.log", _epoch(8, 45))
    assert box.run(_epoch(8, 45)) == []  # once a day


def test_no_login_prompt_after_a_login_or_without_a_key(box: Box) -> None:
    box.touch(box.host / "kite" / "kite-token.env", _epoch(8, 38))
    box.touch(box.host / "logs" / "engine.log", _epoch(8, 40))
    assert box.run(_epoch(8, 40)) == []
    box.touch(box.host / "kite" / "kite-token.env", _epoch(8, 30) - 86400)
    box.touch(box.host / "logs" / "engine.log", _epoch(8, 40))
    sent = box.run(_epoch(8, 41))
    assert len(sent) == 1
    assert "send /login to the bot for the link" in sent[0]


def test_missing_kite_login_alerts_once_then_resolves(box: Box) -> None:
    box.touch(box.host / "kite" / "kite-token.env", _epoch(8, 40) - 86400)  # yesterday's
    box.touch(box.host / "logs" / "engine.log", _epoch(8, 50))
    sent = box.run(_epoch(8, 51))
    assert [s.split("|")[0] for s in sent] == ["CRITICAL"]
    assert "No Kite login today" in sent[0]
    assert box.run(_epoch(8, 52)) == []  # not repeated
    box.touch(box.host / "kite" / "kite-token.env", _epoch(8, 53))
    box.touch(box.host / "logs" / "engine.log", _epoch(8, 54))
    sent = box.run(_epoch(8, 55))
    assert "Kite login received at 08:53" in sent[0]
    assert sent[1].startswith("INFO|Ready")


def test_no_login_check_on_a_holiday(box: Box) -> None:
    box.touch(box.host / "logs" / "engine.log", _epoch(9, 0))
    sent = box.run(_epoch(9, 0), ALGOT_WATCHDOG_TRADING_DAY="0")
    assert sent == ["INFO|Ready: engine running, no trading today, " + sent[0].split(", ")[-1]]


def test_engine_down_restarted_and_silent(box: Box) -> None:
    box.touch(box.host / "kite" / "kite-token.env", _epoch(8, 40))
    box.engine("exited", 0)
    sent = box.run(_epoch(10, 0))
    assert len(sent) == 1
    assert sent[0].startswith("CRITICAL|Engine container algot-engine-1 is exited")
    box.engine("running", 1)
    box.touch(box.host / "logs" / "engine.log", _epoch(10, 4))
    sent = box.run(_epoch(10, 5))
    assert sent[0] == "INFO|Engine container is running again."
    assert sent[1].startswith("WARNING|Engine container restarted (restart count 0 -> 1)")
    # log silent for 10 minutes while the container claims to run: hung
    sent = box.run(_epoch(10, 15))
    assert any(s.startswith("CRITICAL|Engine log silent") for s in sent)


def test_disk_and_missing_backup(box: Box) -> None:
    box.touch(box.host / "kite" / "kite-token.env", _epoch(8, 40))
    box.touch(box.host / "logs" / "engine.log", _epoch(16, 35))
    sent = box.run(_epoch(16, 35), ALGOT_WATCHDOG_MIN_FREE_GB="999999999")
    assert any(s.startswith("WARNING|Only") for s in sent)
    assert any(s.startswith("WARNING|No database backup from today") for s in sent)
    stamp = time.strftime("%Y%m%d", time.gmtime(_epoch(16, 0)))
    (box.host / "backups" / f"algot-{stamp}T103000Z.dump").write_text("x")
    sent = box.run(_epoch(16, 40), ALGOT_WATCHDOG_CRIT_FREE_GB="999999999")
    assert any(s.startswith("CRITICAL|Only") for s in sent)
    assert not any("No database backup" in s for s in sent)


def _notify(tmp: Path, env_text: str | None, *args: str) -> subprocess.CompletedProcess[str]:
    bindir = tmp / "nbin"
    bindir.mkdir(exist_ok=True)
    curl = bindir / "curl"
    curl.write_text('#!/usr/bin/env bash\ncat >"$CURL_STDIN"; echo "$@" >"$CURL_ARGS"\n')
    curl.chmod(0o755)
    if env_text is not None:
        (tmp / "telegram.env").write_text(env_text)
    env = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "ALGOT_HOST_DIR": str(tmp),
        "CURL_STDIN": str(tmp / "stdin"),
        "CURL_ARGS": str(tmp / "args"),
    }
    return subprocess.run(  # noqa: S603
        [str(NOTIFY), *args], env=env, capture_output=True, text=True, check=False
    )


def test_notify_keeps_the_token_off_the_command_line(tmp_path: Path) -> None:
    res = _notify(
        tmp_path,
        'ALGOT_TELEGRAM_BOT_TOKEN="123:SECRET"\nALGOT_TELEGRAM_CHAT_ID=42\n',
        "CRITICAL",
        "engine",
        "down",
    )
    assert res.returncode == 0, res.stderr
    assert "bot123:SECRET/sendMessage" in (tmp_path / "stdin").read_text()
    args = (tmp_path / "args").read_text()
    assert "SECRET" not in args
    assert "chat_id=42" in args
    assert "engine down" in args


def test_notify_without_config_or_with_bad_usage(tmp_path: Path) -> None:
    assert _notify(tmp_path, None, "INFO", "x").returncode == 3
    assert _notify(tmp_path, None, "LOUD", "x").returncode == 64
    assert _notify(tmp_path, None, "INFO").returncode == 64
