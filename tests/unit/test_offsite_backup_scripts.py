"""deploy/backup-offsite.sh and deploy/restore-test.sh: guards that run before any AWS or
database work (the AWS and PostgreSQL steps themselves are exercised on the server)."""

from __future__ import annotations

import hashlib
import os
import subprocess
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
OFFSITE = ROOT / "deploy" / "backup-offsite.sh"
RESTORE = ROOT / "deploy" / "restore-test.sh"
IST = ZoneInfo("Asia/Kolkata")

FAKE_DOCKER = """#!/usr/bin/env bash
echo "docker $*" >>"$DOCKER_LOG"
case " $* " in
  *" head-object "*) stat -c %s "$HEAD_SIZE_OF" ;;
esac
"""


def _env(tmp: Path, **extra: str) -> dict[str, str]:
    bindir = tmp / "bin"
    bindir.mkdir(exist_ok=True)
    docker = bindir / "docker"
    docker.write_text(FAKE_DOCKER)
    docker.chmod(0o755)
    notify = bindir / "notify"
    notify.write_text('#!/usr/bin/env bash\necho "$1|$2" >>"$NOTIFY_LOG"\n')
    notify.chmod(0o755)
    return {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "ALGOT_HOST_DIR": str(tmp),
        "DOCKER_LOG": str(tmp / "docker.log"),
        "NOTIFY_LOG": str(tmp / "notify.log"),
        "ALGOT_NOTIFY": str(notify),
        **extra,
    }


def _dump(tmp: Path, stamp: str = "20261215T103000Z", *, good: bool = True) -> Path:
    backups = tmp / "backups"
    backups.mkdir(exist_ok=True)
    dump = backups / f"algot-{stamp}.dump"
    dump.write_bytes(b"PGDMP fake")
    digest = hashlib.sha256(b"PGDMP fake" if good else b"other").hexdigest()
    (backups / f"{dump.name}.sha256").write_text(f"{digest}  {dump.name}\n")
    return dump


def _run(script: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [str(script), *args], env=env, capture_output=True, text=True, check=False
    )


def test_offsite_needs_a_bucket(tmp_path: Path) -> None:
    _dump(tmp_path)
    assert _run(OFFSITE, _env(tmp_path)).returncode == 3
    (tmp_path / "backup-offsite.env").write_text("ALGOT_BACKUP_S3_URI=https://example.com/x\n")
    assert _run(OFFSITE, _env(tmp_path)).returncode == 3


def test_offsite_uploads_once_and_checks_the_size(tmp_path: Path) -> None:
    dump = _dump(tmp_path)
    (tmp_path / "backups" / "algot-20261215T103000Z.roles.sql").write_text("CREATE ROLE x;")
    _dump(tmp_path, "20261214T103000Z")  # older: not copied
    (tmp_path / "backup-offsite.env").write_text('ALGOT_BACKUP_S3_URI="s3://algot-bk-1/db/"\n')
    env = _env(tmp_path, HEAD_SIZE_OF=str(dump))
    res = _run(OFFSITE, env)
    assert res.returncode == 0, res.stderr
    log = (tmp_path / "docker.log").read_text()
    assert "s3://algot-bk-1/db/algot-20261215T103000Z.dump" in log
    assert "algot-20261215T103000Z.roles.sql" in log
    assert "20261214" not in log
    assert "--key db/algot-20261215T103000Z.dump" in log
    assert "--network host" in log
    assert "s3 rm" not in log
    assert (tmp_path / "backups" / ".offsite" / f"{dump.name}.ok").exists()
    res = _run(OFFSITE, env)
    assert "already copied" in res.stdout


def test_offsite_refuses_a_bad_checksum_or_size(tmp_path: Path) -> None:
    _dump(tmp_path, good=False)
    (tmp_path / "backup-offsite.env").write_text("ALGOT_BACKUP_S3_URI=s3://algot-bk-1\n")
    res = _run(OFFSITE, _env(tmp_path))
    assert res.returncode == 1
    assert not (tmp_path / "docker.log").exists()
    dump = _dump(tmp_path)
    other = tmp_path / "other"
    other.write_text("a different size")
    res = _run(OFFSITE, _env(tmp_path, HEAD_SIZE_OF=str(other)))
    assert res.returncode == 1
    assert "size mismatch" in res.stderr
    assert not (tmp_path / "backups" / ".offsite" / f"{dump.name}.ok").exists()


def _at(hh: int, mm: int, day: int = 15) -> str:  # 15 Dec 2026 is a Tuesday
    return str(int(datetime(2026, 12, day, hh, mm, tzinfo=IST).timestamp()))


def test_restore_refuses_market_hours_low_disk_and_bad_checksum(tmp_path: Path) -> None:
    _dump(tmp_path)
    res = _run(RESTORE, _env(tmp_path, ALGOT_RESTORE_NOW=_at(10, 0)))
    assert res.returncode == 1
    assert "market hours" in res.stderr
    res = _run(
        RESTORE,
        _env(tmp_path, ALGOT_RESTORE_NOW=_at(17, 0), ALGOT_RESTORE_MIN_FREE_GB="999999999"),
    )
    assert res.returncode == 1
    assert "not starting" in res.stderr
    bad = _dump(tmp_path, "20261216T103000Z", good=False)
    res = _run(RESTORE, _env(tmp_path, ALGOT_RESTORE_NOW=_at(10, 0, day=19)), str(bad))
    assert res.returncode == 1
    assert "checksum mismatch" in res.stderr
    assert _run(RESTORE, _env(tmp_path), "--bogus").returncode in (1, 64)
