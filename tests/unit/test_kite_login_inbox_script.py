"""deploy/kite-login-inbox.sh: the host half of the Telegram /login (ADR-0026)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy" / "kite-login-inbox.sh"
NOW = 1_797_000_000

FAKE_DOCKER = """#!/usr/bin/env bash
echo "$*" >>"$DOCKER_LOG"
cat "$FAKE_OUT" 2>/dev/null
exit "$(cat "$FAKE_RC")"
"""
FAKE_NOTIFY = """#!/usr/bin/env bash
echo "$1|$2" >>"$NOTIFY_LOG"
"""


class Box:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.host = tmp / "host"
        (self.host / "login-inbox").mkdir(parents=True)
        self.inbox = self.host / "login-inbox" / "kite-request.txt"
        for name, body in (("docker", FAKE_DOCKER), ("notify", FAKE_NOTIFY)):
            f = tmp / name
            f.write_text(body)
            f.chmod(0o755)
        self.rc(0)

    def rc(self, code: int, out: str = "") -> None:
        (self.tmp / "rc").write_text(str(code))
        (self.tmp / "out").write_text(out)

    def request(self, age_s: int = 10) -> None:
        self.inbox.write_text("tok\n")
        os.utime(self.inbox, (NOW - age_s, NOW - age_s))

    def run(self) -> tuple[int, list[str], list[str]]:
        env = {
            **os.environ,
            "ALGOT_HOST_DIR": str(self.host),
            "ALGOT_NOTIFY": str(self.tmp / "notify"),
            "ALGOT_DOCKER": str(self.tmp / "docker"),
            "ALGOT_LOGIN_NOW": str(NOW),
            "DOCKER_LOG": str(self.tmp / "docker.log"),
            "NOTIFY_LOG": str(self.tmp / "notify.log"),
            "FAKE_RC": str(self.tmp / "rc"),
            "FAKE_OUT": str(self.tmp / "out"),
        }
        res = subprocess.run(  # noqa: S603
            [str(SCRIPT)], env=env, capture_output=True, text=True, check=False
        )

        def lines(name: str) -> list[str]:
            f = self.tmp / name
            return f.read_text().splitlines() if f.exists() else []

        return res.returncode, lines("docker.log"), lines("notify.log")


@pytest.fixture
def box(tmp_path: Path) -> Box:
    return Box(tmp_path)


def test_nothing_to_do_without_a_request(box: Box) -> None:
    assert box.run() == (0, [], [])


def test_login_runs_in_the_jobs_container_and_reports_ok(box: Box) -> None:
    box.request()
    rc, docker, sent = box.run()
    assert rc == 0
    assert len(docker) == 1
    assert "run --rm -T jobs kite login --env paper" in docker[0]
    assert "--request-file /app/var/login-inbox/kite-request.txt" in docker[0]
    assert "--token-file /app/var/kite/kite-token.env" in docker[0]
    assert len(sent) == 1
    assert sent[0].startswith("INFO|Kite login OK at ")
    assert not box.inbox.exists()


def test_failed_login_alerts_with_the_reason_and_drops_the_request(box: Box) -> None:
    box.request()
    box.rc(1, "noise\nKite error: Kite refused the login (HTTP 403)\n")
    rc, _, sent = box.run()
    assert rc == 1
    assert sent == [
        "CRITICAL|Kite login from Telegram failed (exit 1): Kite error: Kite refused the login "
        "(HTTP 403). Send /login for a new link and log in again, or run Kite-Login.cmd."
    ]
    assert not box.inbox.exists()


def test_stale_request_is_dropped_without_trying(box: Box) -> None:
    box.request(age_s=900)
    rc, docker, sent = box.run()
    assert (rc, docker) == (0, [])
    assert sent[0].startswith("WARNING|Kite login request from Telegram was 15 min old")
    assert not box.inbox.exists()
