"""Compliance loaders against PostgreSQL: provenance, coverage, conflicts, fail-closed reads."""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from algot.backtest.db import NIFTY_50_TOKEN, DbDataset
from algot.cli import main
from algot.marketdata.compliance import loaders as cl
from algot.marketdata.compliance.store import Dataset, covered_dates, load_evidence
from tests.compliance_seed import COMPLIANCE_TABLES

pytestmark = pytest.mark.db

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "compliance"
IST = timezone(timedelta(hours=5, minutes=30))
DAYS = [date(2026, 3, 2) + timedelta(days=i) for i in range(5)]  # Mon 2 to Fri 6 March
A, B, N = 101, 102, 103


def _wipe(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL algot.allow_prune = 'on'"))
        for table in (
            *COMPLIANCE_TABLES,
            "events",
            "symbol_changes",
            "candles_1m",
            "fo_membership",
            "index_membership",
            "corporate_actions",
            "market_halts",
            "trading_calendar",
            "instruments",
        ):
            conn.execute(text(f"DELETE FROM {table}"))


@pytest.fixture
def db(migrated_db: Engine) -> Iterator[Engine]:
    _wipe(migrated_db)
    with migrated_db.begin() as conn:
        for d in DAYS:
            conn.execute(
                text(
                    "INSERT INTO trading_calendar (trade_date, session_type, open_time,"
                    " close_time) VALUES (:d, 'NORMAL', '09:15', '15:30')"
                ),
                {"d": d},
            )
        for tok, sym in ((A, "AAA"), (B, "BBB"), (N, "NEWCO"), (NIFTY_50_TOKEN, "NIFTY 50")):
            conn.execute(
                text(
                    "INSERT INTO instruments (instrument_token, exchange, tradingsymbol,"
                    " instrument_type, segment, tick_size, lot_size, valid_from) VALUES"
                    " (:t, 'NSE', :s, 'EQ', 'NSE', 0.05, 1, '2020-01-01')"
                ),
                {"t": tok, "s": sym},
            )
        # OLDCO was renamed NEWCO from 5 March: the 3 March ban on OLDCO belongs to NEWCO.
        conn.execute(
            text(
                "INSERT INTO symbol_changes (old_symbol, new_symbol, effective_date, source)"
                " VALUES ('OLDCO', 'NEWCO', '2026-03-05', 't')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO fo_membership (tradingsymbol, instrument_token, from_date, source)"
                " VALUES ('AAA', :a, '2026-01-01', 't'), ('BBB', :b, '2026-01-01', 't'),"
                " ('NEWCO', :n, '2026-01-01', 't')"
            ),
            {"a": A, "b": B, "n": N},
        )
    yield migrated_db
    _wipe(migrated_db)


def _copy(src: Path, dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    for p in src.iterdir():
        shutil.copy(p, dest / p.name)
    return dest


@pytest.mark.req("A-COMPLIANCE-EVIDENCE", "A-DATA-PROVENANCE")
def test_ban_loader_provenance_idempotence_and_conflicts(db: Engine, tmp_path: Path) -> None:
    folder = _copy(FIX / "fo_ban", tmp_path / "ban")
    files = sorted(folder.iterdir())
    rep = cl.load_ban_files(db, files)
    assert rep.ok, rep.errors
    assert sorted(rep.dates) == [date(2026, 3, 3), date(2026, 3, 4)]
    assert rep.rows == 2
    with db.connect() as conn:
        bans = conn.execute(
            text("SELECT trade_date, symbol, raw_symbol FROM fo_ban_entries ORDER BY symbol")
        ).all()
        files_rows = conn.execute(
            text(
                "SELECT uri, sha256, fetched_at_basis, size_bytes, rows, file_date, source,"
                " loader_version FROM compliance_files ORDER BY uri"
            )
        ).all()
    assert [tuple(r) for r in bans] == [
        (date(2026, 3, 3), "BBB", "BBB"),
        (date(2026, 3, 3), "NEWCO", "OLDCO"),  # resolved to the company's latest symbol
    ]
    first = files_rows[0]
    assert first.uri == "fo_secban_03032026.csv"
    assert first.sha256 == hashlib.sha256(files[0].read_bytes()).hexdigest()
    assert (first.fetched_at_basis, first.rows, first.file_date) == ("file_mtime", 2, DAYS[1])
    assert (first.source, first.loader_version) == ("nse_fo_secban", "compliance-1")
    assert first.size_bytes == files[0].stat().st_size

    again = cl.load_ban_files(db, files)
    assert (again.new_files, again.dates, len(again.already)) == (0, [], 2)

    # A different file for a covered date is refused, then accepted only with replace.
    other = tmp_path / "other" / "fo_secban_03032026.csv"
    other.parent.mkdir()
    other.write_bytes(b"Securities in Ban For Trade Date 03-MAR-2026:\n1,AAA\n")
    refused = cl.load_ban_files(db, [other])
    assert not refused.ok
    assert "already covered" in refused.errors[0]
    at = datetime(2026, 3, 2, 18, 30, tzinfo=IST)
    replaced = cl.load_ban_files(db, [other], fetched_at=at, replace=True)
    assert replaced.ok
    with db.connect() as conn:
        now_banned = conn.execute(
            text("SELECT symbol FROM fo_ban_entries WHERE trade_date = '2026-03-03'")
        ).scalars()
        assert list(now_banned) == ["AAA"]
        n_files, basis = conn.execute(
            text(
                "SELECT count(*), max(fetched_at_basis) FILTER (WHERE fetched_at = :at)"
                " FROM compliance_files"
            ),
            {"at": at},
        ).one()
    assert (n_files, basis) == (3, "declared")  # the superseded file stays as history

    bad = tmp_path / "bad" / "fo_secban_05032026.csv"
    bad.parent.mkdir()
    bad.write_bytes(b"a file in some other layout\n")
    broken = cl.load_ban_files(db, [bad])
    assert broken.errors
    assert broken.files == 0
    with db.connect() as conn:
        assert DAYS[3] not in covered_dates(conn, DAYS[0], DAYS[-1])[Dataset.FO_BAN]


def test_compliance_files_are_immutable(db: Engine) -> None:
    cl.load_ban_files(db, sorted((FIX / "fo_ban").iterdir()))
    with pytest.raises(DBAPIError, match="append-only"), db.begin() as conn:
        conn.execute(text("UPDATE compliance_files SET uri = 'x'"))
    with pytest.raises(DBAPIError, match="append-only"), db.begin() as conn:
        conn.execute(text("DELETE FROM compliance_files"))


@pytest.mark.req("A-COMPLIANCE-EVIDENCE")
def test_band_loader_applies_to_the_next_session(db: Engine, tmp_path: Path) -> None:
    files = sorted((FIX / "price_bands").iterdir())
    rep = cl.load_band_files(db, files, DAYS)
    assert rep.ok, rep.errors
    assert sorted(rep.dates) == [DAYS[1], DAYS[2]]  # lists dated 2 and 3 March
    with db.connect() as conn:
        ev = load_evidence(conn, DAYS[0], DAYS[-1], symbols=["AAA", "BBB", "CCC"])
    assert ev.band("AAA", DAYS[1]) == ("DYNAMIC", None)
    assert ev.band("BBB", DAYS[1]) == ("FIXED", 20.0)  # EQ series, not BE
    assert ev.band("BBB", DAYS[2]) == ("FIXED", 10.0)
    assert ev.band("CCC", DAYS[2]) is None  # list for 4 March has no CCC row
    assert ev.band("AAA", DAYS[0]) is None  # no list dated before 2 March
    last = tmp_path / "sec_list_06032026.csv"
    last.write_bytes(files[0].read_bytes() + b"ZZZ,EQ,z,5,\n")
    undated = tmp_path / "sec_list.csv"
    undated.write_bytes(files[0].read_bytes())
    errs = cl.load_band_files(db, [last, undated], DAYS).errors
    assert len(errs) == 2
    assert "no session after" in errs[0]
    assert "no DDMMYYYY" in errs[1]


@pytest.mark.req("A-COMPLIANCE-EVIDENCE")
def test_surveillance_snapshot_and_history(db: Engine, tmp_path: Path) -> None:
    opens = {
        d: datetime.combine(d, datetime.min.time(), IST).replace(hour=9, minute=15) for d in DAYS
    }
    asm, gsm = FIX / "surveillance" / "asm.json", FIX / "surveillance" / "gsm.json"
    evening = datetime(2026, 3, 4, 19, 0, tzinfo=IST)
    snap = cl.load_surveillance_snapshot(db, asm, gsm, opens, fetched_at=evening)
    assert snap.ok, snap.errors
    assert snap.dates == [DAYS[3]]  # fetched after the 4 March close: applies on 5 March
    assert snap.files == 2
    hist = FIX / "surveillance" / "history.csv"
    rep = cl.load_surveillance_intervals(db, hist, DAYS[0], DAYS[2], DAYS)
    assert rep.ok, rep.errors
    assert rep.dates == DAYS[:3]
    overlap = cl.load_surveillance_intervals(db, hist, DAYS[2], DAYS[3], DAYS)
    assert "already covered" in overlap.errors[0]
    empty = cl.load_surveillance_intervals(db, hist, date(2026, 4, 1), date(2026, 4, 2), DAYS)
    assert "no sessions" in empty.errors[0]
    missing_gsm = cl.load_surveillance_snapshot(db, asm, tmp_path / "nope.json", opens)
    assert missing_gsm.errors
    with db.connect() as conn:
        ev = load_evidence(conn, DAYS[0], DAYS[-1])
        stages = conn.execute(
            text(
                "SELECT trade_date, symbol, framework, stage, raw_symbol FROM surveillance_entries"
                " ORDER BY trade_date, symbol"
            )
        ).all()
    assert ev.under_surveillance("AAA", DAYS[0]) is False
    assert ev.under_surveillance("AAA", DAYS[1]) is True
    assert ev.under_surveillance("NEWCO", DAYS[0]) is True  # OLDCO under GSM, resolved
    assert ev.under_surveillance("CCC", DAYS[3]) is True
    assert ev.under_surveillance("AAA", DAYS[4]) is None  # 6 March not covered
    assert (DAYS[3], "DDD", "GSM", "0", "DDD") in [tuple(r) for r in stages]

    rep2 = cl.coverage_report(db, DAYS)
    assert rep2.gaps["SURVEILLANCE"] == [DAYS[4]]
    assert rep2.gaps["FO_BAN"] == DAYS
    assert not rep2.complete
    md = rep2.to_markdown()
    assert "| SURVEILLANCE | 4 | 1 | 2026-03-06 |" in md


@pytest.mark.req("A-COMPLIANCE-EVIDENCE", "A-DATA-PROVENANCE")
def test_archive_surveillance_list_applies_to_the_next_session(db: Engine, tmp_path: Path) -> None:
    files = [
        FIX / "surveillance" / "REG_IND020326.csv",
        FIX / "surveillance" / "REG1_IND030326.csv",
    ]
    rep = cl.load_reg_ind_files(db, files, DAYS)
    assert rep.ok, rep.errors
    assert rep.dates == [DAYS[1], DAYS[2]]  # dated 2 and 3 March: apply on 3 and 4 March
    assert rep.rows == 5
    again = cl.load_reg_ind_files(db, files, DAYS)
    assert (again.dates, again.already, again.new_files) == ([], [DAYS[1], DAYS[2]], 0)
    with db.connect() as conn:
        ev = load_evidence(conn, DAYS[0], DAYS[-1])
        cov = covered_dates(conn, DAYS[0], DAYS[-1])
        src = conn.execute(
            text("SELECT source, file_date FROM compliance_files ORDER BY file_date")
        ).all()
    assert cov[Dataset.SURVEILLANCE] == {DAYS[1], DAYS[2]}  # ASM and GSM both claimed
    assert [tuple(r) for r in src] == [
        ("nse_archive_reg_ind", date(2026, 3, 2)),
        ("nse_archive_reg_ind", date(2026, 3, 3)),
    ]
    assert ev.under_surveillance("BBB", DAYS[1]) is True  # GSM IV
    assert ev.under_surveillance("AAA", DAYS[1]) is False
    assert ev.under_surveillance("AAA", DAYS[2]) is True  # long-term ASM
    assert ev.under_surveillance("BBB", DAYS[2]) is False
    assert ev.under_surveillance("NEWCO", DAYS[2]) is True  # OLDCO, resolved
    assert ev.under_surveillance("AAA", DAYS[0]) is None
    # A different file for a covered date is refused; a bad name or layout claims nothing.
    other = tmp_path / "REG_IND030326.csv"
    other.write_bytes(files[1].read_bytes().replace(b"AAA,100,1", b"AAA,100,2"))
    unnamed = tmp_path / "surveillance.csv"
    unnamed.write_bytes(files[1].read_bytes())
    late = tmp_path / "REG1_IND060326.csv"
    late.write_bytes(files[1].read_bytes())
    errs = cl.load_reg_ind_files(db, [other, unnamed, late], DAYS).errors
    assert len(errs) == 3
    assert "already covered" in errs[0]
    assert "REG1_IND" in errs[1]
    assert "no session after" in errs[2]
    assert cl.load_reg_ind_files(db, [other], DAYS, replace=True).dates == [DAYS[2]]


@pytest.mark.req("A-COMPLIANCE-EVIDENCE", "A-FILTER-EVIDENCE")
def test_dataset_reads_loaded_evidence_and_hashes_it(db: Engine) -> None:
    cl.load_ban_files(db, sorted((FIX / "fo_ban").iterdir()))
    cl.load_band_files(db, sorted((FIX / "price_bands").iterdir()), DAYS)
    ds = DbDataset(db, DAYS[0], DAYS[-1])
    before = ds.data_hash()
    ev = ds.evidence(N, DAYS[1])
    assert (ev.fo_ban, ev.surveillance, ev.band_kind) == (True, None, None)  # NEWCO: no band row
    assert ds.evidence(A, DAYS[2]).fo_ban is False
    assert ds.evidence(A, DAYS[2]).band_kind == "DYNAMIC"
    assert ds.evidence(A, DAYS[0]).fo_ban is None
    gaps = ds.compliance_gaps(DAYS[0], DAYS[-1])
    assert gaps["SURVEILLANCE"] == DAYS
    assert gaps["FO_BAN"] == [DAYS[0], DAYS[3], DAYS[4]]
    assert gaps["PRICE_BAND"] == [DAYS[0], DAYS[3], DAYS[4]]
    empty = DbDataset(db, date(2026, 3, 9), date(2026, 3, 9))
    assert empty.compliance_gaps(date(2026, 3, 9), date(2026, 3, 9))["FO_BAN"] == []
    # A newly loaded file changes the data hash (runs record the evidence they read).
    asm, gsm = FIX / "surveillance" / "asm.json", FIX / "surveillance" / "gsm.json"
    opens = {d: datetime.combine(d, datetime.min.time(), IST).replace(hour=9) for d in DAYS}
    cl.load_surveillance_snapshot(db, asm, gsm, opens, fetched_at=datetime(2026, 3, 1, tzinfo=UTC))
    assert DbDataset(db, DAYS[0], DAYS[-1]).data_hash() != before


def test_cli_compliance_commands(
    db: Engine,
    db_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("ALGOT_DATABASE_URL", db_url)
    base = ["--env", "paper"]
    ban = _copy(FIX / "fo_ban", tmp_path / "ban")
    bands = _copy(FIX / "price_bands", tmp_path / "bands")
    assert main(["data", "compliance-ban", *base, "--dir", str(ban)]) == 0
    assert "FO_BAN: 2 files (2 new), 2 dates claimed" in capsys.readouterr().out
    assert main(["data", "compliance-bands", *base, "--dir", str(bands)]) == 0
    snap = [
        "--snapshot",
        str(FIX / "surveillance" / "asm.json"),
        str(FIX / "surveillance" / "gsm.json"),
    ]
    at = "2026-03-02T20:00:00+05:30"
    assert main(["data", "compliance-surveillance", *base, *snap, "--fetched-at", at]) == 0
    hist = ["--intervals", str(FIX / "surveillance" / "history.csv")]
    assert main(["data", "compliance-surveillance", *base, *hist]) == 2  # needs the window
    window = ["--covers-from", "2026-03-04", "--covers-to", "2026-03-04"]
    assert main(["data", "compliance-surveillance", *base, *hist, *window]) == 0
    capsys.readouterr()
    empty = tmp_path / "empty"
    empty.mkdir()
    assert main(["data", "compliance-ban", *base, "--dir", str(empty)]) == 1
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "fo_secban_05032026.csv").write_text("garbage\n")
    assert main(["data", "compliance-ban", *base, "--dir", str(bad)]) == 1
    assert "error: fo_secban_05032026.csv" in capsys.readouterr().out
    cov = ["data", "compliance-coverage", *base, "--from", "2026-03-03", "--to", "2026-03-04"]
    assert main([*cov, "--out", str(tmp_path)]) == 0
    assert "missing {'FO_BAN': 0, 'SURVEILLANCE': 0, 'PRICE_BAND': 0}" in capsys.readouterr().out
    assert (
        main([*cov[:-4], "--from", "2026-03-02", "--to", "2026-03-06", "--out", str(tmp_path)]) == 1
    )
    report = tmp_path / "compliance_coverage_20260302_20260306.md"
    assert "| FO_BAN | 2 | 3 | 2026-03-02 |" in report.read_text()
    with db.connect() as conn:
        payloads = conn.execute(
            text("SELECT payload FROM events WHERE type = 'compliance_loaded'")
        ).scalars()
        kinds = sorted((p if isinstance(p, dict) else json.loads(p))["dataset"] for p in payloads)
    assert kinds == ["FO_BAN", "FO_BAN", "PRICE_BAND", "SURVEILLANCE", "SURVEILLANCE"]
    arch = _copy(FIX / "surveillance", tmp_path / "reg")
    for extra in arch.iterdir():
        if not extra.name.startswith("REG"):
            extra.unlink()
    capsys.readouterr()
    reg = ["--archive", "--dir", str(arch), "--replace"]
    assert main(["data", "compliance-surveillance", *base, *reg]) == 0
    assert "SURVEILLANCE: 2 files (2 new)" in capsys.readouterr().out
    assert main(["data", "compliance-surveillance", *base, "--archive", "--dir", str(empty)]) == 1
    bad_at = ["--fetched-at", "2026-03-02T20:00:00"]
    with pytest.raises(SystemExit):
        main(["data", "compliance-surveillance", *base, *snap, *bad_at])
