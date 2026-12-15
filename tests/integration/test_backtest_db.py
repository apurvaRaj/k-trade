"""M3 against PostgreSQL: dataset read path, run records, the one-shot holdout."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine, text

from algot.backtest import store
from algot.backtest.db import NIFTY_50_TOKEN, DbDataset
from algot.backtest.runner import HoldoutError
from algot.cli import main
from algot.engine.app import ExitCode
from algot.marketdata.historical import ensure_partitions
from tests.compliance_seed import COMPLIANCE_TABLES, seed_compliance

pytestmark = pytest.mark.db

DAYS = [date(2026, 3, 2) + timedelta(days=i) for i in range(12)]
DAYS = [d for d in DAYS if d.weekday() < 5]  # 2 to 17 March 2026, no NSE holiday
A, B = 101, 102


def utc(d: date, hh: int, mm: int) -> datetime:
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=UTC) - timedelta(hours=5, minutes=30)


def _wipe(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL algot.allow_prune = 'on'"))
        for table in (
            *COMPLIANCE_TABLES,
            "runs",
            "config_versions",
            "candles_1m",
            "fo_membership",
            "index_membership",
            "corporate_actions",
            "market_halts",
            "events",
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
                    "INSERT INTO trading_calendar (trade_date, session_type, open_time, close_time)"
                    " VALUES (:d, 'NORMAL', '09:15', '15:30')"
                ),
                {"d": d},
            )
        conn.execute(
            text(
                "INSERT INTO trading_calendar (trade_date, session_type, open_time, close_time) "
                "VALUES ('2026-03-18', 'SPECIAL', '10:00', '11:00')"
            )
        )
        for tok, sym, typ, seg in (
            (A, "AAA", "EQ", "NSE"),
            (B, "BBB", "EQ", "NSE"),
            (NIFTY_50_TOKEN, "NIFTY 50", "INDEX", "INDICES"),
        ):
            conn.execute(
                text(
                    "INSERT INTO instruments (instrument_token, exchange, tradingsymbol,"
                    " instrument_type, segment, tick_size, lot_size, valid_from) VALUES"
                    " (:t, 'NSE', :s, :ty, :seg, 0.05, 1, '2020-01-01')"
                ),
                {"t": tok, "s": sym, "ty": typ, "seg": seg},
            )
        conn.execute(
            text(
                "INSERT INTO fo_membership (tradingsymbol, instrument_token, from_date, to_date,"
                " source) VALUES ('AAA', :a, '2026-03-01', NULL, 't'),"
                " ('BBB', :b, '2026-03-10', NULL, 't')"
            ),
            {"a": A, "b": B},
        )
        conn.execute(
            text(
                "INSERT INTO index_membership (instrument_token, index_name, from_date, source)"
                " VALUES (:a, 'NIFTY 500', '2026-01-01', 't')"
            ),
            {"a": A},
        )
        # 1:2 split after the download date: every stored bar is halved on read.
        conn.execute(
            text(
                "INSERT INTO corporate_actions (instrument_token, ex_date, action_type, ratio_from,"
                " ratio_to, source) VALUES (:a, '2026-12-31', 'SPLIT', 1, 2, 't')"
            ),
            {"a": A},
        )
        conn.execute(
            text(
                "INSERT INTO market_halts (instrument_token, kind, start_ts, end_ts, source)"
                " VALUES (:b, 'CIRCUIT_LOCK', :s, :e, 't')"
            ),
            {"b": B, "s": utc(DAYS[-2], 14, 0), "e": utc(DAYS[-2], 15, 30)},
        )
        # Complete lists for every day; BBB banned on DAYS[5]; AAA under ASM on DAYS[6].
        seed_compliance(
            conn,
            DAYS,
            ["AAA", "BBB"],
            banned={DAYS[5]: {"BBB"}},
            surveillance={DAYS[6]: {"AAA"}},
            bands={"BBB": 20.0},
        )
        ensure_partitions(conn, DAYS[0], DAYS[-1])
        rows = []
        for d in DAYS:
            for tok, px in ((A, 1000.0), (B, 500.0), (NIFTY_50_TOKEN, 24_000.0)):
                for i in range(375):
                    ts = utc(d, 9, 15) + timedelta(minutes=i)
                    vol = 0 if tok == NIFTY_50_TOKEN else 100
                    rows.append(
                        {
                            "t": tok,
                            "ts": ts,
                            "o": px,
                            "h": px + 1,
                            "l": px - 1,
                            "c": px + (0.5 if i == 374 else 0),
                            "v": vol,
                        }
                    )
        conn.execute(
            text(
                "INSERT INTO candles_1m (instrument_token, source, ts, open, high, low, close,"
                " volume) VALUES (:t, 'kite_hist', :ts, :o, :h, :l, :c, :v)"
            ),
            rows,
        )
    yield migrated_db
    _wipe(migrated_db)


def test_db_dataset_reads_adjusted_bars_and_evidence(db: Engine) -> None:
    ds = DbDataset(db, DAYS[3], DAYS[-1])
    assert list(ds.sessions()) == DAYS[3:]  # the special session is excluded
    assert list(ds.calendar()) == DAYS
    assert set(ds.instruments()) == {A, B, NIFTY_50_TOKEN}
    assert ds.instruments()[A].tick_paise == 5
    bars = ds.minute_bars(A, DAYS[4])
    assert len(bars) == 375
    assert bars[0].ts.hour == 9
    assert bars[0].ts.minute == 15
    assert bars[0].open == pytest.approx(500.0)  # split-adjusted on read
    assert bars[0].volume == 200
    daily = ds.daily(A)
    assert len(daily) == len(DAYS)
    assert daily[0].open == pytest.approx(500.0)
    assert daily[0].close == pytest.approx(500.25)
    assert daily[0].volume == 375 * 200
    assert ds.daily(B)[0].close == pytest.approx(500.5)
    assert ds.evidence(A, DAYS[4]).fo_member is True
    assert ds.evidence(B, DAYS[4]).fo_member is False  # member only from 10 March
    assert ds.evidence(B, DAYS[6]).fo_member is True  # research: point-in-time, 10 March
    assert ds.evidence(B, DAYS[-1]).locked_prev_close is True
    assert ds.evidence(A, DAYS[-1]).locked_prev_close is None
    assert ds.evidence(A, DAYS[4]).nifty500 is True
    assert ds.evidence(999, DAYS[4]).fo_member is None
    a4, b5, a6 = ds.evidence(A, DAYS[4]), ds.evidence(B, DAYS[5]), ds.evidence(A, DAYS[6])
    assert (a4.fo_ban, a4.surveillance, a4.band_kind, a4.band_pct) == (
        False,
        False,
        "DYNAMIC",
        None,
    )
    assert b5.fo_ban is True
    assert (b5.band_kind, b5.band_pct) == ("FIXED", 20.0)
    assert a6.surveillance is True
    assert ds.compliance_gaps(DAYS[3], DAYS[-1]) == {
        "FO_BAN": [],
        "SURVEILLANCE": [],
        "PRICE_BAND": [],
    }
    h = ds.data_hash()
    assert len(h) == 64
    assert h == ds.data_hash()
    for d in DAYS:
        ds.minute_bars(A, d)  # exercises the day cache
    assert ds.minute_bars(A, DAYS[0])


@pytest.mark.req("FR-18", "A-STATISTICS")
def test_engine_fo_membership_is_the_previous_sessions(db: Engine) -> None:
    """docs/oms.md item 17 (approved): on day D the engine, paper and live alike, uses the
    previous session's F&O list, the newest one known before 09:15."""
    ds = DbDataset(db, DAYS[3], DAYS[-1], fo_membership_from_previous_session=True)
    assert ds.evidence(B, DAYS[6]).fo_member is False  # joins 10 March; 9 March decides
    assert ds.evidence(B, DAYS[7]).fo_member is True  # 11 March: 10 March's list
    assert ds.evidence(A, DAYS[0]).fo_member is None  # no previous session: fail closed
    assert ds.evidence(999, DAYS[4]).fo_member is None


def test_engine_universe_uses_the_previous_session_rule(
    db: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    from algot.backtest import db as db_module
    from algot.engine.daily import db_universe

    seen: list[bool] = []
    real = db_module.DbDataset

    class Spy(real):  # type: ignore[misc,valid-type]
        def __init__(self, *args: object, **kwargs: object) -> None:
            seen.append(bool(kwargs.get("fo_membership_from_previous_session")))
            super().__init__(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(db_module, "DbDataset", Spy)
    db_universe(db, DAYS[7])
    assert seen == [True]


@pytest.mark.req("FR-18", "A-STATISTICS")
def test_research_backtests_use_the_previous_session_rule(
    db: Engine, db_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spec v1.2 section 14: research uses the same F&O list as the engine."""
    from algot.backtest import db as db_module

    seen: list[bool] = []
    real = db_module.DbDataset

    class Spy(real):  # type: ignore[misc,valid-type]
        def __init__(self, *args: object, **kwargs: object) -> None:
            seen.append(bool(kwargs.get("fo_membership_from_previous_session")))
            super().__init__(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(db_module, "DbDataset", Spy)
    monkeypatch.setenv("ALGOT_DATABASE_URL", db_url)
    base = ["--env", "backtest", "--family", "orb", "--out", str(tmp_path)]
    assert main(["backtest", "run", *base, "--from", str(DAYS[0]), "--to", str(DAYS[-1])]) == 0
    assert seen
    assert all(seen)


def test_holdout_is_spent_once_per_family(db: Engine) -> None:
    with db.begin() as conn:
        cv = store.config_version(conn, "h1", "{}")
        assert store.config_version(conn, "h1", "{}") == cv
        rid = store.start_run(
            conn,
            git="x",
            config_version_id=cv,
            data_hash="d",
            family="orb",
            holdout=False,
            notes={},
        )
        store.finish_run(conn, rid, "COMPLETED", {"ok": True})
        assert not store.holdout_spent(conn, "orb")
        store.start_run(
            conn, git="x", config_version_id=cv, data_hash="d", family="orb", holdout=True, notes={}
        )
        assert store.holdout_spent(conn, "orb")
        with pytest.raises(HoldoutError, match="already been spent"):
            store.start_run(
                conn,
                git="x",
                config_version_id=cv,
                data_hash="d",
                family="orb",
                holdout=True,
                notes={},
            )
        store.start_run(
            conn,
            git="x",
            config_version_id=cv,
            data_hash="d",
            family="vwap",
            holdout=True,
            notes={},
        )
    assert store.git_sha(Path("/nonexistent")) == "unknown"


def test_cli_records_runs_and_refuses_a_second_holdout(
    db: Engine,
    db_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("ALGOT_DATABASE_URL", db_url)
    base = ["--env", "backtest", "--family", "orb", "--out", str(tmp_path)]
    assert main(["backtest", "run", *base, "--from", str(DAYS[0]), "--to", str(DAYS[-1])]) == 0
    run = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    with db.connect() as conn:
        status, notes = conn.execute(
            text("SELECT status, notes FROM runs WHERE id = :i"), {"i": run["run"]}
        ).one()
    assert status == "COMPLETED"
    assert json.loads(notes)["trades_sha256"]
    report = {
        "meta": {"family": "orb", "run_id": None},
        "plan": {"first": "2025-03-01", "d_end": str(DAYS[-1])},
        "sides": {"LONG": {"enabled": True}, "SHORT": {"enabled": False}},
        "final_params": {"LONG": "n=15,k=2,stop=or_mid,target=none", "SHORT": None},
    }
    rp = tmp_path / "report.json"
    rp.write_text(json.dumps(report))
    hold = ["backtest", "holdout", *base, "--report", str(rp), "--confirm-holdout"]
    assert main(hold) == 0
    capsys.readouterr()
    assert main(hold) == ExitCode.CONFIG_ERROR
    assert "already been spent" in capsys.readouterr().err
    wrong = tmp_path / "wrong.json"
    wrong.write_text(json.dumps({**report, "meta": {"family": "vwap"}}))
    assert (
        main(["backtest", "holdout", *base, "--report", str(wrong), "--confirm-holdout"])
        == ExitCode.CONFIG_ERROR
    )
    none = tmp_path / "none.json"
    none.write_text(json.dumps({**report, "final_params": {"LONG": None}}))
    assert (
        main(["backtest", "holdout", *base, "--report", str(none), "--confirm-holdout"])
        == ExitCode.CONFIG_ERROR
    )


@pytest.mark.req("A-COMPLIANCE-EVIDENCE")
def test_holdout_refused_and_run_fails_closed_without_compliance_evidence(
    db: Engine,
    db_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("ALGOT_DATABASE_URL", db_url)
    with db.begin() as conn:
        conn.execute(
            text("DELETE FROM compliance_coverage WHERE dataset = 'FO_BAN' AND trade_date = :d"),
            {"d": DAYS[-1]},
        )
    base = ["--env", "backtest", "--family", "orb", "--out", str(tmp_path)]
    report = {
        "meta": {"family": "orb", "run_id": None},
        "plan": {"first": "2025-03-01", "d_end": str(DAYS[-1])},
        "sides": {"LONG": {"enabled": True}},
        "final_params": {"LONG": "n=15,k=2,stop=or_mid,target=none"},
    }
    rp = tmp_path / "report.json"
    rp.write_text(json.dumps(report))
    hold = ["backtest", "holdout", *base, "--report", str(rp), "--confirm-holdout"]
    assert main(hold) == ExitCode.CONFIG_ERROR
    assert "refusing to spend the holdout" in capsys.readouterr().err
    with db.connect() as conn:
        assert not store.holdout_spent(conn, "orb")  # nothing was spent
    period = ["--from", str(DAYS[0]), "--to", str(DAYS[-1])]
    assert main(["backtest", "run", *base, *period]) == 0
    out = Path(json.loads(capsys.readouterr().out.strip().splitlines()[-1])["out"])
    summary = json.loads((out / "summary.json").read_text())
    assert summary["compliance"] == "fail_closed"
    assert summary["gate_eligible"] is False
    assert summary["compliance_missing_sessions"] == {
        "FO_BAN": 1,
        "SURVEILLANCE": 0,
        "PRICE_BAND": 0,
    }
    assert summary["excluded"]["compliance_missing_ban"] == 2  # AAA and BBB on that day
    assert main(["backtest", "run", *base, *period, "--exploratory"]) == 0
    out2 = Path(json.loads(capsys.readouterr().out.strip().splitlines()[-1])["out"])
    explore = json.loads((out2 / "summary.json").read_text())
    assert explore["compliance"] == "estimate"
    assert "compliance_missing_ban" not in explore["excluded"]


def test_daily_bars_scale_past_the_bind_parameter_limit(db: Engine) -> None:
    """A full research period has more instrument-days than PostgreSQL's 65,535 bind
    parameters; daily bars must not need one parameter per instrument-day (15 Dec 2026)."""
    tokens = list(range(5_000, 5_040))
    first, n_days = date(2023, 1, 2), 830  # 40 x 830 = 33,200 instrument-days
    with db.begin() as conn:
        ensure_partitions(conn, first, first + timedelta(days=n_days))
        for t in tokens:
            conn.execute(
                text(
                    "INSERT INTO instruments (instrument_token, exchange, tradingsymbol,"
                    " instrument_type, segment, tick_size, lot_size, valid_from) VALUES"
                    " (:t, 'NSE', :s, 'EQ', 'NSE', 0.05, 1, '2020-01-01')"
                ),
                {"t": t, "s": f"S{t}"},
            )
        # Two bars a day: 09:15 opens at 100 + day, 15:29 closes at 200 + day.
        conn.execute(
            text(
                "INSERT INTO candles_1m (instrument_token, source, ts, open, high, low, close,"
                " volume) SELECT t, 'kite_hist', (d + time '09:15') AT TIME ZONE 'Asia/Kolkata'"
                " + m * interval '374 minutes', 100 + i + m, 300 + i, 50, 200 + i - (1 - m) * 50,"
                " 10 FROM unnest(CAST(:toks AS bigint[])) AS t,"
                " generate_series(0, :n - 1) AS i,"
                " LATERAL (SELECT CAST(:first AS date) + i AS d) x,"
                " generate_series(0, 1) AS m"
            ),
            {"toks": tokens, "n": n_days, "first": first},
        )
    ds = DbDataset(db, DAYS[0], DAYS[-1], tokens=tokens)
    with db.connect() as conn:
        daily = ds._load_daily(conn, first, first + timedelta(days=n_days))
    assert sum(len(v) for v in daily.values()) == len(tokens) * n_days
    bar = daily[tokens[0]][10]
    assert bar.day == first + timedelta(days=10)
    assert (bar.open, bar.close, bar.high, bar.low, bar.volume) == (110.0, 210.0, 310.0, 50.0, 20)


def test_movers_report_from_the_database(
    db: Engine,
    db_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("ALGOT_DATABASE_URL", db_url)
    base = ["backtest", "movers", "--env", "backtest", "--out", str(tmp_path)]
    assert main(base) == 0  # default: the latest session with kite_hist candles
    out = capsys.readouterr().out
    assert f"# Movers report, {DAYS[-1]}" in out  # flat test market: no movers listed
    assert (tmp_path / f"movers-{DAYS[-1]}" / "movers.csv").read_text().startswith("day,kind")
    assert main([*base, "--date", str(DAYS[-3])]) == 0
    capsys.readouterr()
    # Holdout sessions are refused (config/backtest.yaml d_end), as are non-sessions.
    assert main([*base, "--date", "2026-07-01"]) == ExitCode.CONFIG_ERROR
    assert "holdout" in capsys.readouterr().err
    assert main([*base, "--date", "2026-03-07"]) == ExitCode.CONFIG_ERROR
