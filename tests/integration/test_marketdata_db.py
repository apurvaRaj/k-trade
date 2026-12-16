"""M2 market data against PostgreSQL: reference data, ingestion, live bars, repair, reports."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Connection, Engine, text

from algot.broker.fixtures import FixtureMarketData
from algot.broker.marketdata import (
    AuthError,
    Candle,
    CandleResponse,
    FeedDisconnected,
    InstrumentRecord,
)
from algot.cli import main
from algot.marketdata import cli as data_cli
from algot.marketdata import corporate_actions as ca
from algot.marketdata import fo_membership as fo
from algot.marketdata import symbol_changes as sc
from algot.marketdata.bars import Bar, BarFlag
from algot.marketdata.calendar import NseCalendar, load_session_days, sync_calendar
from algot.marketdata.completeness import build_report
from algot.marketdata.historical import (
    backfill,
    candle_data_hash,
    ingest_response,
    record_download,
    repull_stale,
    stale_histories,
)
from algot.marketdata.instruments import symbol_map, sync_instruments
from algot.marketdata.live import persist_live_bars
from algot.marketdata.repair import eod_repair

pytestmark = pytest.mark.db

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "kite"
NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
REL = 738561
D3, D4 = date(2026, 12, 3), date(2026, 12, 4)


def ist(d: date, hh: int, mm: int) -> datetime:
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=UTC) - timedelta(hours=5, minutes=30)


def _wipe(conn: Connection) -> None:
    conn.execute(text("SET LOCAL algot.allow_prune = 'on'"))
    for table in (
        "candles_1m",
        "hist_downloads",
        "symbol_changes",
        "fo_membership",
        "index_membership",
        "corporate_actions",
        "market_halts",
        "alerts_outbox",  # references events; engine tests alert on a weekday (Kite login)
        "events",
        "daily_ledger",
        "trading_calendar",
        "instruments",
    ):
        conn.execute(text(f"DELETE FROM {table}"))


@pytest.fixture
def db(migrated_db: Engine) -> Iterator[Engine]:
    """Reference data loaded; everything wiped afterwards (jobs commit their own work)."""
    with migrated_db.begin() as conn:
        _wipe(conn)
        sync_calendar(conn, NseCalendar.load())
        sync_instruments(
            conn, FixtureMarketData(FIXTURES).fetch_instruments("NSE"), date(2026, 12, 1), NOW
        )
    yield migrated_db
    with migrated_db.begin() as conn:
        _wipe(conn)


@pytest.fixture
def sessions(db: Engine) -> dict[date, Any]:
    with db.connect() as conn:
        return load_session_days(conn, date(2026, 11, 1), date(2026, 12, 31))


def _rows(conn: Connection, sql: str, **p: Any) -> list[Any]:
    return list(conn.execute(text(sql), p).all())


# ---------------------------------------------------------------- reference data


@pytest.mark.req("FR-01")
def test_calendar_sync_is_idempotent_and_writes_breaks_as_halts(db: Engine) -> None:
    with db.begin() as conn:
        n = sync_calendar(conn, NseCalendar.load())
        again = sync_calendar(conn, NseCalendar.load())
        assert n == again == sum(366 if y % 4 == 0 else 365 for y in NseCalendar.load().years)
        day = _rows(
            conn, "SELECT session_type FROM trading_calendar WHERE trade_date = '2026-01-26'"
        )
        assert day[0][0] == "HOLIDAY"
        halts = _rows(conn, "SELECT count(*) FROM market_halts WHERE source = 'nse_calendar'")
        assert halts[0][0] == 2


@pytest.mark.req("FR-01")
def test_instrument_sync_adds_renames_and_retires(db: Engine) -> None:
    with db.begin() as conn:
        tracked = _rows(conn, "SELECT tradingsymbol FROM instruments ORDER BY 1")
        assert [r[0] for r in tracked] == [
            "ACC-BE",
            "BHARTIARTL",
            "INFY",
            "LIQUIDBEES",
            "NIFTY 50",
            "RELIANCE",
            "TCS",
        ]
        recs = [
            InstrumentRecord(REL, "NSE", "RIL", "Reliance", "EQ", "NSE", Decimal("0.1"), 1),
            InstrumentRecord(1, "NSE", "NEWCO", None, "EQ", "NSE", Decimal("0.05"), 1),
        ]
        r = sync_instruments(conn, recs, date(2026, 12, 7), NOW)
        assert (r.added, r.updated, r.renamed, r.retired) == (1, 1, 1, 6)
        rel = _rows(
            conn,
            "SELECT tradingsymbol, valid_to FROM instruments WHERE instrument_token = :t",
            t=REL,
        )
        assert rel[0] == ("RIL", None)
        infy = _rows(conn, "SELECT valid_to FROM instruments WHERE tradingsymbol = 'INFY'")
        assert infy[0][0] == date(2026, 12, 6)
        events = _rows(conn, "SELECT payload FROM events WHERE type = 'instrument_changed'")
        assert events[0][0] == {"token": REL, "from": "RELIANCE", "to": "RIL"}
        assert symbol_map(conn)["RIL"] == REL


@pytest.mark.req("FR-02")
def test_fo_membership_keeps_delisted_symbols_without_a_token(db: Engine) -> None:
    days = [D3, D4]
    with db.begin() as conn:
        res = fo.store_membership(
            conn, {D3: {"RELIANCE", "GONECO"}, D4: {"RELIANCE"}}, days, symbol_map(conn)
        )
        assert res.unmapped_symbols == ["GONECO"]
        rows = _rows(
            conn,
            "SELECT tradingsymbol, instrument_token, from_date, to_date"
            " FROM fo_membership ORDER BY 1",
        )
        assert rows == [("GONECO", None, D3, D3), ("RELIANCE", REL, D3, D4)]
        fo.store_membership(conn, {D3: {"RELIANCE"}}, [D3], symbol_map(conn))  # rebuild replaces
        assert len(_rows(conn, "SELECT 1 FROM fo_membership")) == 1


@pytest.mark.req("FR-02")
def test_fo_membership_merges_renamed_symbols_into_one_company(db: Engine) -> None:
    with db.begin() as conn:
        changes = sc.parse_symbol_change_csv(
            "SM_NAME,SM_KEY_SYMBOL,SM_NEW_SYMBOL,SM_APPLICABLE_FROM\n"
            "Reliance Industries,RELOLD,RELIANCE,04-DEC-2026\n"
        )
        assert sc.store_symbol_changes(conn, changes, "test") == 1
        assert sc.store_symbol_changes(conn, changes, "test2") == 1  # upsert, no duplicate
        resolver = sc.load_resolver(conn)
        res = fo.store_membership(
            conn, {D3: {"RELOLD"}, D4: {"RELIANCE"}}, [D3, D4], symbol_map(conn), resolver
        )
        assert res.renamed == {"RELOLD": "RELIANCE"}
        assert res.unmapped_symbols == []
        rows = _rows(
            conn, "SELECT tradingsymbol, instrument_token, from_date, to_date FROM fo_membership"
        )
        assert rows == [("RELIANCE", REL, D3, D4)]
        acts = [ca.Action("RELOLD", D3, "SPLIT", Decimal(1), Decimal(5))]
        assert ca.store_actions(conn, acts, symbol_map(conn), "test", resolver) == []


def test_corporate_actions_upsert_and_report_unmapped(db: Engine) -> None:
    acts = [
        ca.Action("RELIANCE", date(2024, 10, 28), "BONUS", Decimal(1), Decimal(2)),
        ca.Action("NOPE", date(2024, 1, 1), "SPLIT", Decimal(1), Decimal(5)),
    ]
    with db.begin() as conn:
        assert ca.store_actions(conn, acts, symbol_map(conn), "test") == ["NOPE"]
        ca.store_actions(conn, acts[:1], symbol_map(conn), "test2")
        rows = _rows(conn, "SELECT instrument_token, action_type, source FROM corporate_actions")
        assert rows == [(REL, "BONUS", "test2")]


# ---------------------------------------------------------------- historical ingestion


def _resp(candles: list[Candle], sha: str = "x" * 64) -> CandleResponse:
    return CandleResponse(REL, ist(D4, 9, 15), ist(D4, 15, 30), candles, sha)


def _c(hh: int, mm: int, close: str = "100", volume: int = 10) -> Candle:
    c = Decimal(close)
    return Candle(ist(D4, hh, mm), c, c + 1, c - 1, c, volume)


@pytest.mark.req("FR-04", "A-DATA-PROVENANCE")
def test_ingestion_is_idempotent_and_logs_corrections_before_updating(
    db: Engine, sessions: dict[date, Any]
) -> None:
    with db.begin() as conn:
        first = ingest_response(conn, _resp([_c(9, 15), _c(9, 16)]), sessions, NOW)
        assert (first.inserted, first.corrected) == (2, 0)
        again = ingest_response(conn, _resp([_c(9, 15), _c(9, 16)]), sessions, NOW)
        assert (again.inserted, again.unchanged) == (0, 2)
        later = NOW + timedelta(days=1)
        fix = ingest_response(conn, _resp([_c(9, 15, "50", 20)]), sessions, later)
        assert (fix.corrected, fix.vanished) == (1, 1)
        corr = _rows(conn, "SELECT payload FROM events WHERE type = 'candle_correction'")[0][0]
        assert corr["changes"][0]["old"][3] == "100.0000"
        assert corr["changes"][0]["new"][3] == "50"
        assert corr["vanished"] == [ist(D4, 9, 16).isoformat()]
        rows = _rows(
            conn,
            "SELECT ts, close, ingest_event_id, ingested_at FROM candles_1m ORDER BY ts",
        )
        assert len(rows) == 2  # the vanished bar is kept, never silently deleted
        assert rows[0].close == Decimal(50)
        assert rows[0].ingest_event_id == fix.event_id
        assert rows[0].ingested_at == later
        assert rows[1].ingest_event_id == first.event_id


@pytest.mark.req("FR-04")
def test_backfill_from_fixtures_validates_and_records_provenance(
    db: Engine, sessions: dict[date, Any]
) -> None:
    src = FixtureMarketData(FIXTURES)
    results = backfill(db, src, [REL], D3, D4, sessions, lambda: NOW)
    assert len(results) == 1
    r = results[0]
    assert r.received == 749
    assert (r.inserted, r.rejected, r.excluded) == (748, 1, 1)
    with db.connect() as conn:
        rej = _rows(conn, "SELECT payload FROM events WHERE type = 'candle_rejected'")
        assert rej[0][0]["reason"] == "ohlc_inconsistent"
        excl = _rows(
            conn,
            "SELECT ts, quality_flags, incomplete_reason FROM candles_1m WHERE quality_flags > 0",
        )
        assert excl == [(ist(D4, 11, 0), int(BarFlag.EXCLUDED), "EXCLUDED")]
        ingest = _rows(conn, "SELECT payload FROM events WHERE type = 'hist_ingest'")[0][0]
        assert len(ingest["response_sha256"]) == 64
        h1 = candle_data_hash(conn, [REL], ist(D3, 9, 15), ist(D4, 15, 30))
    again = backfill(db, src, [REL], D3, D4, sessions, lambda: NOW)
    assert again[0].unchanged == 748
    with db.connect() as conn:
        assert candle_data_hash(conn, [REL], ist(D3, 9, 15), ist(D4, 15, 30)) == h1
        assert h1[1] == 748


@pytest.mark.req("FR-04")
def test_a_full_55_day_response_is_stored(db: Engine) -> None:
    """About 14,000 bars: more bind parameters than PostgreSQL takes in one statement."""
    start, end = date(2026, 9, 1), date(2026, 10, 25)
    with db.connect() as conn:
        days = load_session_days(conn, start, end)
    one = Decimal(100)
    candles = [
        Candle(s.open_at() + timedelta(minutes=m), one, one, one, one, 10)
        for s in days.values()
        if s.is_trading
        for m in range(int((s.close_at() - s.open_at()).total_seconds()) // 60)
    ]
    assert len(candles) * 13 > 65_535
    resp = CandleResponse(REL, ist(start, 9, 15), ist(end, 15, 30), candles, "x" * 64)
    with db.begin() as conn:
        first = ingest_response(conn, resp, days, NOW)
        again = ingest_response(conn, resp, days, NOW)
        stored = _rows(conn, "SELECT count(*) FROM candles_1m WHERE source = 'kite_hist'")[0][0]
    assert (first.inserted, first.rejected) == (len(candles), 0)
    assert again.unchanged == stored == len(candles)


@pytest.mark.req("FR-04")
def test_download_dates_are_recorded_per_instrument(db: Engine, sessions: dict[date, Any]) -> None:
    src = FixtureMarketData(FIXTURES)
    backfill(db, src, [REL], D3, D4, sessions, lambda: NOW)
    q = "SELECT covered_from, covered_to, oldest_pull_on, last_pull_on FROM hist_downloads"
    with db.begin() as conn:
        assert _rows(conn, q) == [(D3, D4, date(2026, 12, 5), date(2026, 12, 5))]
        # A partial pull later keeps the oldest basis; a full one resets it.
        record_download(conn, REL, D4, D4, date(2026, 12, 9), NOW)
        assert _rows(conn, q) == [(D3, D4, date(2026, 12, 5), date(2026, 12, 9))]
        record_download(conn, REL, D3, D4, date(2026, 12, 10), NOW)
        assert _rows(conn, q) == [(D3, D4, date(2026, 12, 10), date(2026, 12, 10))]


@pytest.mark.req("FR-04", "A-DATA-PROVENANCE")
def test_a_later_split_makes_history_stale_and_repull_resets_it(
    db: Engine, sessions: dict[date, Any]
) -> None:
    src = FixtureMarketData(FIXTURES)
    backfill(db, src, [REL], D3, D4, sessions, lambda: NOW)  # pulled 5 Dec
    with db.begin() as conn:
        acts = [
            ca.Action("RELIANCE", D4, "SPLIT", Decimal(1), Decimal(2)),  # before the pull
            ca.Action("RELIANCE", date(2026, 12, 8), "BONUS", Decimal(1), Decimal(2)),
        ]
        ca.store_actions(conn, acts, symbol_map(conn), "test")
        assert stale_histories(conn, date(2026, 12, 8)) == []  # not ex before today yet
        stale = stale_histories(conn, date(2026, 12, 9))
        assert [(s.instrument_token, s.ex_dates) for s in stale] == [(REL, [date(2026, 12, 8)])]
    later = datetime(2026, 12, 9, 6, 0, tzinfo=UTC)
    done, results = repull_stale(db, src, sessions, lambda: later)
    assert [s.instrument_token for s in done] == [REL]
    assert results[0].unchanged == 748
    with db.connect() as conn:
        assert stale_histories(conn, date(2026, 12, 9)) == []
        ev = _rows(conn, "SELECT payload FROM events WHERE type = 'hist_repull'")[0][0]
        assert ev["ex_dates"] == ["2026-12-08"]


def test_candles_outside_sessions_are_rejected(db: Engine, sessions: dict[date, Any]) -> None:
    sat = Candle(ist(date(2026, 12, 5), 10, 0), Decimal(1), Decimal(1), Decimal(1), Decimal(1), 1)
    late = _c(15, 30)
    odd = Candle(ist(D4, 10, 0) + timedelta(seconds=5), *[Decimal(1)] * 4, 1)
    neg = Candle(ist(D4, 10, 1), Decimal(0), Decimal(1), Decimal(0), Decimal(1), 1)
    with db.begin() as conn:
        r = ingest_response(conn, _resp([sat, late, odd, neg, _c(10, 2), _c(10, 2)]), sessions, NOW)
        reasons = sorted(x["reason"] for x in r.rejects)
        assert reasons == [
            "duplicate_timestamp",
            "non_positive_price",
            "not_a_trading_day",
            "outside_session",
            "timestamp_not_minute",
        ]


# ---------------------------------------------------------------- live bars and repair


def _bar(minute: int, volume: int, flags: BarFlag = BarFlag.NONE, close: str = "1300") -> Bar:
    c = Decimal(close)
    return Bar(REL, ist(D4, 9, 15) + timedelta(minutes=minute), c, c, c, c, volume, 0, flags, 1)


@pytest.mark.req("A-DATA-PROVENANCE")
def test_live_bars_are_never_overwritten(db: Engine) -> None:
    assert persist_live_bars(db, [_bar(0, 10)]) == 1
    assert persist_live_bars(db, [_bar(0, 99), _bar(1, 5)]) == 1
    with db.connect() as conn:
        rows = _rows(conn, "SELECT volume FROM candles_1m WHERE source = 'live' ORDER BY ts")
        assert [r[0] for r in rows] == [10, 5]
    assert persist_live_bars(db, []) == 0


def test_eod_repair_categorises_every_difference_and_settles_preopen(
    db: Engine, sessions: dict[date, Any]
) -> None:
    hist = {
        c.ts: c
        for c in FixtureMarketData(FIXTURES)
        .fetch_minute_candles(REL, ist(D4, 9, 15), ist(D4, 15, 30))
        .candles
    }
    live: list[Bar] = []
    for minute in range(375):
        ts = ist(D4, 9, 15) + timedelta(minutes=minute)
        h = hist.get(ts)
        if minute == 1:
            continue  # feed gap: hist_only
        if h is None or h.high < h.low:  # 10:00 missing, 12:00 rejected: live saw trades
            live.append(_bar(minute, 500))
            continue
        if minute == 3:
            live.append(
                Bar(REL, ts, h.open, h.high, h.low, h.close, h.volume, 0, BarFlag.INCOMPLETE, 1)
            )
            continue
        vol = h.volume * 2 if minute == 4 else h.volume
        live.append(Bar(REL, ts, h.open, h.high, h.low, h.close, vol, 0, BarFlag.NONE, 1))
    persist_live_bars(db, live)
    with db.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO events (type, payload, occurred_at) VALUES ('live_session', :p, now())"
            ),
            {
                "p": json.dumps(
                    {
                        "session_open": ist(D4, 9, 15).isoformat(),
                        "tokens": {str(REL): {"preopen_volume": 70_000}},
                    }
                )
            },
        )
    report = eod_repair(db, FixtureMarketData(FIXTURES), sessions[D4], [REL], sessions, lambda: NOW)
    t = report.totals()
    assert t["hist_only"] == 1
    assert t["live_unusable"] == 1
    assert t["volume_diff"] == 1
    assert t["live_traded_hist_missing"] == 2
    assert t["price_diff"] == 0
    assert sum(t.values()) == 375
    # A single instrument cannot settle the convention: needs at least 3 agreeing samples.
    assert report.preopen["votes"] == {"excludes_preopen": 1}
    assert report.preopen["verdict"] == "inconclusive"


# ---------------------------------------------------------------- completeness


@pytest.mark.req("A-COMPLETENESS")
def test_completeness_report_counts_five_categories_and_survivorship(
    db: Engine, sessions: dict[date, Any]
) -> None:
    backfill(db, FixtureMarketData(FIXTURES), [REL], D3, D4, sessions, lambda: NOW)
    persist_live_bars(db, [_bar(45, 400)])  # live saw trades at 10:00 where the broker has none
    with db.begin() as conn:
        tokens = symbol_map(conn)
        fo.store_membership(
            conn,
            {D3: {"RELIANCE", "INFY", "GONECO"}, D4: {"RELIANCE", "INFY", "GONECO"}},
            [D3, D4],
            tokens,
        )
        conn.execute(
            text(
                "INSERT INTO market_halts (instrument_token, kind, start_ts, end_ts, source)"
                " VALUES (:t, 'CIRCUIT_LOCK', :a, :b, 'test')"
            ),
            {"t": REL, "a": ist(D3, 14, 0), "b": ist(D3, 14, 10)},
        )
        report = build_report(conn, sessions, D3, D4)
    totals = report.totals()
    # RELIANCE only (INFY and GONECO have no history). As an F&O stock in the closing-auction
    # window it trades continuously to 15:15 on 3 and 4 Dec 2026: 360 minutes a day, and the
    # fixture's 15:15-15:29 bars are not expected minutes.
    assert totals["expected"] == 720
    assert [d.expected for d in report.days] == [360, 360]
    assert totals["halt"] == 10
    assert totals["excluded"] == 2  # the 11:00 spike and the rejected 12:00 bar
    assert totals["missing"] == 1  # 10:00 on 4 Dec, live evidence of trades
    assert totals["unresolved"] == 0
    assert totals["complete"] == 720 - 10 - 2 - 1
    assert report.history == {"full": ["RELIANCE"], "partial": [], "none": ["GONECO", "INFY"]}
    assert (report.no_history, report.members) == (2, 3)
    assert report.no_history_pct() == Decimal("66.67")
    assert report.no_history_flagged
    assert report.summary()["no_history_members"] == 2
    assert "Members with no history (not in the minute counts): **2** of 3" in (
        report.to_markdown()
    )
    with db.connect() as conn:
        lenient = build_report(conn, sessions, D3, D4, no_history_flag_pct=Decimal(70))
    assert not lenient.no_history_flagged
    assert "FLAGGED" not in lenient.to_markdown()
    assert report.gap_pct() == Decimal("0.1389")
    assert not report.passes
    assert "FAIL" in report.to_markdown()
    assert report.to_csv().splitlines()[0].startswith("instrument_token,trade_date,expected")


def test_completeness_counts_a_missing_day_as_unresolved(
    db: Engine, sessions: dict[date, Any]
) -> None:
    backfill(db, FixtureMarketData(FIXTURES), [REL], D4, D4, sessions, lambda: NOW)
    with db.begin() as conn:
        report = build_report(conn, sessions, D3, D4, tokens=[REL])
    assert report.history["partial"] == [str(REL)]
    # 3 Dec has no data at all; 10:00 on 4 Dec is a gap with no live evidence. No F&O
    # membership is stored, so the token keeps the 15:30 close of non-F&O stocks.
    assert report.totals()["unresolved"] == 375 + 1


@pytest.mark.req("A-COMPLETENESS")
def test_completeness_uses_the_fo_close_for_explicit_tokens_on_member_days(
    db: Engine, sessions: dict[date, Any]
) -> None:
    backfill(db, FixtureMarketData(FIXTURES), [REL], D3, D4, sessions, lambda: NOW)
    with db.begin() as conn:
        fo.store_membership(conn, {D4: {"RELIANCE"}}, [D3, D4], symbol_map(conn))
        report = build_report(conn, sessions, D3, D4, tokens=[REL])
    assert [(d.trade_date, d.expected) for d in report.days] == [(D3, 375), (D4, 360)]


# ---------------------------------------------------------------- CLI end to end


def test_cli_data_commands_with_fixtures(
    db: Engine, db_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: Any
) -> None:
    monkeypatch.setenv("ALGOT_DATABASE_URL", db_url)
    base = ["--env", "paper", "--fixtures", str(FIXTURES)]
    assert main(["data", "calendar-sync", *base]) == 0
    assert main(["data", "instruments-sync", *base, "--date", "2026-12-01"]) == 0
    bhav = tmp_path / "bhav"
    bhav.mkdir()
    for d in (D3, D4):
        (bhav / f"{d}.csv").write_text(
            "TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt\n"
            f"{d},{d},FO,NSE,STF,2,,RELIANCE,,2026-12-29\n"
        )
    sym = tmp_path / "symbolchange.csv"
    sym.write_text("Old Reliance,RELOLD,RELIANCE,01-JAN-2020\n")
    assert main(["data", "symbol-changes", *base, "--csv", str(sym)]) == 0
    assert main(["data", "fo-membership", *base, "--bhav-dir", str(bhav)]) == 0
    assert main(["data", "backfill", *base, "--from", "2026-12-03", "--to", "2026-12-04"]) == 0
    assert main(["data", "eod", *base, "--date", "2026-12-04", "--symbols", "RELIANCE"]) == 0
    assert main(["data", "eod", *base, "--date", "2026-12-05", "--symbols", "RELIANCE"]) == 1
    out = tmp_path / "reports"
    rc = main(
        [
            "data",
            "completeness",
            *base,
            "--from",
            "2026-12-03",
            "--to",
            "2026-12-04",
            "--out",
            str(out),
        ]
    )
    assert rc == 1  # unresolved 10:00 gap fails the 0.1% target on 750 minutes
    assert (out / "completeness_20261203_20261204.md").exists()
    csv_path = tmp_path / "ca.csv"
    csv_path.write_text(
        '"SYMBOL","SERIES","PURPOSE","EX-DATE"\n"RELIANCE","EQ","Bonus 1:1","28-Oct-2024"\n'
    )
    assert main(["data", "corporate-actions", *base, "--csv", str(csv_path)]) == 0
    halts = tmp_path / "halts.csv"
    halts.write_text(
        "symbol,kind,start,end,source,note\n"
        "RELIANCE,HALT,2026-12-04 10:00,2026-12-04 10:15,nse,test\n"
    )
    assert main(["data", "halts", *base, "--csv", str(halts)]) == 0
    assert main(["data", "repull-adjusted", *base]) == 0
    assert (
        main(
            [
                "data",
                "backfill",
                *base,
                "--from",
                "2026-12-03",
                "--to",
                "2026-12-04",
                "--symbols",
                "NOPE",
            ]
        )
        == 2
    )
    printed = capsys.readouterr().out
    assert "fo_membership: 1 periods" in printed
    assert "symbol changes: 1 loaded" in printed
    assert "no history: 0 of 1 members (0.00%)" in printed
    assert "repull: 0 histories re-downloaded" in printed
    assert "backfill: 1 instruments" in printed


def test_cli_needs_kite_credentials_without_fixtures(
    db: Engine, db_url: str, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setenv("ALGOT_DATABASE_URL", db_url)
    monkeypatch.delenv("ALGOT_KITE_API_KEY", raising=False)
    monkeypatch.delenv("ALGOT_KITE_ACCESS_TOKEN", raising=False)
    assert main(["data", "instruments-sync", "--env", "paper"]) == 2
    assert "ALGOT_KITE_ACCESS_TOKEN" in capsys.readouterr().err


def test_cli_record_keeps_bars_and_asks_for_a_login_when_kite_refuses(
    db: Engine, db_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: Any
) -> None:
    class RefusedFeed:
        def __init__(self, *args: Any, **kwargs: Any) -> None: ...

        async def events(self, tokens: Any) -> Any:
            yield FeedDisconnected(ist(D4, 10, 0), "InvalidStatus")
            raise AuthError("live feed: access token rejected; log in again")

    class Friday:
        def now(self) -> datetime:
            return ist(D4, 10, 0)

    monkeypatch.setenv("ALGOT_DATABASE_URL", db_url)
    monkeypatch.setenv("ALGOT_KITE_API_KEY", "k")
    monkeypatch.setenv("ALGOT_KITE_ACCESS_TOKEN", "t")
    monkeypatch.setattr(data_cli, "KiteTickFeed", RefusedFeed)
    monkeypatch.setattr(data_cli, "WallClock", Friday)
    monkeypatch.setattr(data_cli, "_data_dir", lambda settings: tmp_path)
    assert main(["data", "record", "--env", "paper", "--symbols", "RELIANCE"]) == 1
    printed = capsys.readouterr()
    assert "record: 0 bars" in printed.out
    assert "log in again" in printed.err
    with db.connect() as conn:
        assert len(_rows(conn, "SELECT 1 FROM events WHERE type = 'live_session'")) == 1


def test_candle_hash_streams_in_batches(
    db: Engine, sessions: dict[date, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same hash whatever the batch size (the rows are streamed, not buffered)."""
    from algot.marketdata import historical

    backfill(db, FixtureMarketData(FIXTURES), [REL], D3, D4, sessions, lambda: NOW)
    with db.connect() as conn:
        whole = candle_data_hash(conn, [REL], ist(D3, 9, 15), ist(D4, 15, 30))
    assert whole[1] == 748
    monkeypatch.setattr(historical, "HASH_BATCH_ROWS", 1)
    with db.connect() as conn:
        assert candle_data_hash(conn, [REL], ist(D3, 9, 15), ist(D4, 15, 30)) == whole
