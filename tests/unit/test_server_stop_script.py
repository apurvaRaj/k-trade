"""deploy/server-stop-inbox.sh: the host half of Telegram /stopserver (ADR-0028)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy" / "server-stop-inbox.sh"
FRIDAY_1700_IST = 1_797_593_400  # Fri 18 Dec 2026 17:00 IST
THURSDAY_1030_IST = 1_797_483_600  # Thu 17 Dec 2026 10:30 IST

FAKE_DOCKER = """#!/usr/bin/env bash
echo "$*" >>"$DOCKER_LOG"
if [[ "$1" == ps ]]; then cat "$FAKE_PS" 2>/dev/null; exit 0; fi
cat "$FAKE_OUT" 2>/dev/null
exit "$(cat "$FAKE_RC")"
"""
FAKE_SYSTEMCTL = """#!/usr/bin/env bash
grep -qx "$3" "$ACTIVE_UNITS" 2>/dev/null
"""
FAKE_CURL = """#!/usr/bin/env bash
case "$*" in
  *api/token*) echo tok ;;
  *instance-id*) cat "$FAKE_ID" ;;
esac
"""
FAKE_NOTIFY = """#!/usr/bin/env bash
echo "$1|$2" >>"$NOTIFY_LOG"
"""


class Box:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.host = tmp / "host"
        (self.host / "login-inbox").mkdir(parents=True)
        self.inbox = self.host / "login-inbox" / "server-stop.txt"
        for name, body in (
            ("docker", FAKE_DOCKER),
            ("systemctl", FAKE_SYSTEMCTL),
            ("curl", FAKE_CURL),
            ("notify", FAKE_NOTIFY),
        ):
            f = tmp / name
            f.write_text(body)
            f.chmod(0o755)
        (tmp / "id").write_text("i-0825d9c228688dc8a")
        self.rc(0)

    def rc(self, code: int, out: str = "") -> None:
        (self.tmp / "rc").write_text(str(code))
        (self.tmp / "out").write_text(out)

    def request(self, mode: str = "normal", *, now: int, age_s: int = 10) -> None:
        self.inbox.write_text(f"{mode} 2026-12-18T11:30:00+00:00\n")
        os.utime(self.inbox, (now - age_s, now - age_s))

    def run(self, now: int) -> tuple[int, list[str], list[str]]:
        env = {
            **os.environ,
            "ALGOT_HOST_DIR": str(self.host),
            "ALGOT_NOTIFY": str(self.tmp / "notify"),
            "ALGOT_DOCKER": str(self.tmp / "docker"),
            "ALGOT_SYSTEMCTL": str(self.tmp / "systemctl"),
            "ALGOT_CURL": str(self.tmp / "curl"),
            "ALGOT_STOP_NOW": str(now),
            "DOCKER_LOG": str(self.tmp / "docker.log"),
            "NOTIFY_LOG": str(self.tmp / "notify.log"),
            "FAKE_RC": str(self.tmp / "rc"),
            "FAKE_OUT": str(self.tmp / "out"),
            "FAKE_PS": str(self.tmp / "ps"),
            "FAKE_ID": str(self.tmp / "id"),
            "ACTIVE_UNITS": str(self.tmp / "active"),
        }
        env.pop("ALGOT_INSTANCE_ID", None)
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


def _stops(docker: list[str]) -> list[str]:
    return [d for d in docker if "stop-instances" in d]


def test_nothing_to_do_without_a_request(box: Box) -> None:
    assert box.run(FRIDAY_1700_IST) == (0, [], [])


def test_idle_host_says_so_then_stops_only_this_instance(box: Box) -> None:
    box.request(now=FRIDAY_1700_IST)
    rc, docker, sent = box.run(FRIDAY_1700_IST)
    assert rc == 0
    (stop,) = _stops(docker)
    assert "ec2 stop-instances --instance-ids i-0825d9c228688dc8a" in stop
    assert "run --rm --network host -e AWS_REGION=ap-south-1 amazon/aws-cli:" in stop
    assert len(sent) == 1
    assert sent[0].startswith("INFO|Stopping the server now (i-0825d9c228688dc8a, asked at 17:00")
    assert not box.inbox.exists()


def test_market_hours_refused_unless_forced(box: Box) -> None:
    box.request(now=THURSDAY_1030_IST)
    rc, docker, sent = box.run(THURSDAY_1030_IST)
    assert (rc, _stops(docker)) == (0, [])
    assert sent[0].startswith("WARNING|Server stop refused: market hours")
    assert not box.inbox.exists()
    box.request("force", now=THURSDAY_1030_IST)
    rc, docker, sent = box.run(THURSDAY_1030_IST)
    assert rc == 0
    assert len(_stops(docker)) == 1
    assert "forced" in sent[-1]


def test_busy_units_and_jobs_runs_block_a_normal_stop(box: Box) -> None:
    (box.tmp / "active").write_text("algot-backup-offsite.service\n")
    (box.tmp / "ps").write_text("abc123\n")
    box.request(now=FRIDAY_1700_IST)
    rc, docker, sent = box.run(FRIDAY_1700_IST)
    assert (rc, _stops(docker)) == (0, [])
    assert sent == [
        "WARNING|Server stop refused: still running: algot-backup-offsite, a jobs run "
        "(backtest or data load). Try later, or send /stopserver force to stop anyway."
    ]
    box.request("force", now=FRIDAY_1700_IST)
    rc, docker, _ = box.run(FRIDAY_1700_IST)
    assert (rc, len(_stops(docker))) == (0, 1)


def test_stale_request_is_dropped(box: Box) -> None:
    box.request(now=FRIDAY_1700_IST, age_s=900)
    rc, docker, sent = box.run(FRIDAY_1700_IST)
    assert (rc, docker) == (0, [])
    assert sent[0].startswith("WARNING|Server stop request from Telegram was 15 min old")
    assert not box.inbox.exists()


def test_failed_ec2_call_and_missing_instance_id_alert(box: Box) -> None:
    box.request(now=FRIDAY_1700_IST)
    box.rc(254, "An error occurred (UnauthorizedOperation) when calling StopInstances\n")
    rc, _, sent = box.run(FRIDAY_1700_IST)
    assert rc == 1
    assert sent[-1].startswith("CRITICAL|Server stop failed (exit 254): An error occurred")
    assert "still running" in sent[-1]
    (box.tmp / "id").write_text("")
    box.request(now=FRIDAY_1700_IST)
    rc, _, sent = box.run(FRIDAY_1700_IST)
    assert rc == 1
    assert "could not read this instance's id" in sent[-1]
