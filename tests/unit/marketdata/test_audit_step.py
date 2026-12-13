"""Pre-open step audit payload: times, result and source file checksums."""

from __future__ import annotations

import hashlib
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from algot.marketdata.cli import step_audit_payload

T0 = datetime(2026, 12, 14, 3, 0, tzinfo=UTC)


def test_payload_lists_recent_source_files_with_checksums(tmp_path: Path) -> None:
    new = tmp_path / "ban" / "fo_secban_14122026.csv"
    new.parent.mkdir()
    new.write_bytes(b"SBIN\n")
    old = tmp_path / "ban" / "old.csv"
    old.write_bytes(b"x")
    ancient = (T0 - timedelta(days=30)).timestamp()
    os.utime(old, (ancient, ancient))
    now = T0.timestamp()
    os.utime(new, (now, now))
    p = step_audit_payload(
        "compliance-ban", date(2026, 12, 14), T0, T0 + timedelta(seconds=9), 0, [new.parent]
    )
    assert p["result"] == "OK"
    assert p["exit_code"] == 0
    assert [f["path"] for f in p["files"]] == [str(new)]
    assert p["files"][0]["sha256"] == hashlib.sha256(b"SBIN\n").hexdigest()


def test_a_failed_step_is_recorded_as_failed(tmp_path: Path) -> None:
    p = step_audit_payload("backfill", date(2026, 12, 14), T0, T0, 1, [tmp_path / "missing"])
    assert (p["result"], p["files"]) == ("FAILED", [])
