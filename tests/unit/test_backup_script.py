"""deploy/backup-db.sh: verified dump, rotation, and compose log rotation."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy" / "backup-db.sh"

FAKE_DOCKER = """#!/usr/bin/env bash
# stand-in for `docker compose ... exec -T postgres <pg_dump|pg_restore>`
case " $* " in
  *" pg_dump "*) [[ -n "${FAKE_FAIL:-}" ]] && exit 1; echo "PGDMP fake" ;;
  *" pg_dumpall "*) [[ -n "${FAKE_ROLES_FAIL:-}" ]] && exit 1; echo "CREATE ROLE algot_engine;" ;;
  *" pg_restore "*) cat >/dev/null ;;
esac
"""


def _run(tmp_path: Path, **extra: str) -> subprocess.CompletedProcess[str]:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    docker = bindir / "docker"
    docker.write_text(FAKE_DOCKER)
    docker.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "ALGOT_HOST_DIR": str(tmp_path),
        **extra,
    }
    return subprocess.run(  # noqa: S603
        [str(SCRIPT)], env=env, capture_output=True, text=True, check=False
    )


def test_backup_writes_checksum_and_rotates(tmp_path: Path) -> None:
    backups = tmp_path / "backups"
    backups.mkdir()
    for day in ("20260101", "20260102", "20260103"):
        (backups / f"algot-{day}T000000Z.dump").write_text("x")
        (backups / f"algot-{day}T000000Z.dump.sha256").write_text("x")
    res = _run(tmp_path, ALGOT_BACKUP_KEEP="2")
    assert res.returncode == 0, res.stderr
    dumps = sorted(p.name for p in backups.glob("algot-*.dump"))
    assert len(dumps) == 2
    assert "algot-20260101T000000Z.dump" not in dumps
    assert not (backups / "algot-20260101T000000Z.dump.sha256").exists()
    assert not list(backups.glob("*.partial"))
    assert len(list(backups.glob("*.sha256"))) == 2
    assert len(list(backups.glob("*.roles.sql"))) == 1  # only the new dump has one


def test_roles_failure_does_not_fail_the_backup(tmp_path: Path) -> None:
    res = _run(tmp_path, FAKE_ROLES_FAIL="1")
    assert res.returncode == 0, res.stderr
    assert "roles were not dumped" in res.stderr
    backups = tmp_path / "backups"
    assert len(list(backups.glob("algot-*.dump"))) == 1
    assert not list(backups.glob("*.roles.sql*"))


def test_failed_dump_deletes_nothing(tmp_path: Path) -> None:
    backups = tmp_path / "backups"
    backups.mkdir()
    old = backups / "algot-20260101T000000Z.dump"
    old.write_text("x")
    res = _run(tmp_path, ALGOT_BACKUP_KEEP="1", FAKE_FAIL="1")
    assert res.returncode != 0
    assert old.exists()
    assert not list(backups.glob("*.partial"))


def test_low_disk_refuses_and_deletes_nothing(tmp_path: Path) -> None:
    backups = tmp_path / "backups"
    backups.mkdir()
    old = backups / "algot-20260101T000000Z.dump"
    old.write_text("x")
    res = _run(tmp_path, ALGOT_BACKUP_MIN_FREE_GB="99999999")
    assert res.returncode == 1
    assert "not starting" in res.stderr
    assert old.exists()
    assert len(list(backups.glob("algot-*.dump"))) == 1


def test_compose_rotates_container_logs() -> None:
    services = yaml.safe_load((ROOT / "deploy" / "docker-compose.yml").read_text())["services"]
    for name in ("postgres", "engine"):
        opts = services[name]["logging"]["options"]
        assert opts["max-size"]
        assert opts["max-file"]
