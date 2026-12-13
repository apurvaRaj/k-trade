"""Paper session on replayed prices (M4b): signal to fill to exit, day-end rules."""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from datetime import date, datetime, time, timedelta
from typing import Any

import pytest
from sqlalchemy import Engine, text

from algot.backtest.families import ORB, VWAP
from algot.backtest.synthetic import SyntheticConfig, make_dataset
from algot.backtest.universe import DayUniverse, Member
from algot.clock import IST
from algot.domain.types import Bar, EntryProposal, Label, Side
from algot.engine.replay import (
    ReplayError,
    default_plan,
    ensure_scratch_database,
    events_from_bars,
    run_replay_day,
    synthetic_events,
    synthetic_universe,
    upsert_synthetic_instruments,
)
from algot.engine.session import UNBLOCK_EVENT, SessionRefused, plan_session
from algot.persistence.db import create_db_engine
from algot.persistence.events import record_event
from algot.risk.costs import Bucket
from algot.settings import Settings
from algot.strategy.base import InstrumentDay

pytestmark = pytest.mark.db

DAY = date(2026, 12, 14)
TOKEN = 990001
OPEN = datetime.combine(DAY, time(9, 15), tzinfo=IST)


class Scripted:
    """A strategy that proposes given entries at given bar indexes."""

    def __init__(self, side: Side, at: Mapping[int, Callable[[Bar], EntryProposal]]) -> None:
        self.family = "orb"
        self.version = f"scripted-{uuid.uuid4().hex[:8]}"
        self.side = side
        self.skips: Counter[str] = Counter()
        self._at = at

    def start_day(self, day: date, instruments: Mapping[int, InstrumentDay]) -> None:
        return None

    def on_bar_close(
        self, ts: datetime, bars: Mapping[int, Bar], index_bar: Bar | None
    ) -> list[EntryProposal]:
        idx = ts.hour * 60 + ts.minute - (9 * 60 + 15)
        make = self._at.get(idx)
        bar = bars.get(TOKEN)
        return [make(bar)] if make is not None and bar is not None else []


def proposal(
    side: Side, *, target: float | None = None, time_exit: time = time(15, 20)
) -> Callable[[Bar], EntryProposal]:
    def make(bar: Bar) -> EntryProposal:
        ref = bar.close
        long = side is Side.LONG
        return EntryProposal(
            family="orb",
            token=TOKEN,
            side=side,
            signal_ts=bar.ts,
            ref_price=ref,
            limit_price=round(ref + 0.1 if long else ref - 0.1, 2),
            stop_trigger=ref - 1 if long else ref + 1,
            stop_limit=ref - 1.5 if long else ref + 1.5,
            target=target,
            time_exit=time_exit,
            priority=1.0,
        )

    return make


def bars(price: Callable[[int], float], volume: Callable[[int], int]) -> list[Bar]:
    out = []
    for i in range(375):
        p = price(i)
        out.append(Bar(OPEN + timedelta(minutes=i), p, p + 0.05, p - 0.05, p, volume(i)))
    return out


def universe(
    band_low: float = 80.0, band_high: float = 120.0, *, fixed: bool = False
) -> DayUniverse:
    ctx = InstrumentDay(
        token=TOKEN,
        symbol="TESTSTK",
        tick_paise=5,
        prev_close=100.0,
        atr=4.0,
        rvol_baseline=None,
        band_low=band_low,
        band_high=band_high,
        short_eligible=True,
        band_fixed=fixed,
    )
    return DayUniverse(DAY, {TOKEN: Member(ctx, Bucket.A, 5e8, {"ban": Label.VERIFIED})})


@pytest.fixture
def db(migrated_db: Engine) -> Iterator[Engine]:
    with migrated_db.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO instruments (instrument_token, exchange, tradingsymbol,"
                " instrument_type, segment, tick_size, lot_size, valid_from) VALUES"
                " (:t, 'NSE', 'TESTSTK', 'EQ', 'NSE', 0.05, 1, '2020-01-01')"
                " ON CONFLICT DO NOTHING"
            ),
            {"t": TOKEN},
        )
    return migrated_db


async def replay(
    db: Engine,
    settings: Settings,
    strategy: Scripted,
    day_bars: list[Bar],
    uni: DayUniverse | None = None,
) -> tuple[uuid.UUID, dict[str, Any]]:
    result = await run_replay_day(
        db=db,
        settings=settings,
        universe=uni or universe(),
        events=events_from_bars(DAY, {TOKEN: day_bars}),
        strategies=[strategy],
        plan=default_plan(DAY, settings),
        index_token=None,
    )
    return result.run_id, result.summary


def positions(db: Engine, run_id: uuid.UUID) -> list[Any]:
    with db.begin() as conn:
        return list(
            conn.execute(
                text(
                    "SELECT id, state, intended_side, net_qty, max_entered_qty, net_pnl"
                    " FROM positions WHERE run_id = :r ORDER BY opened_at"
                ),
                {"r": run_id},
            )
        )


def legs(db: Engine, position_id: uuid.UUID) -> list[tuple[str, str]]:
    with db.begin() as conn:
        return [
            (r[0], r[1])
            for r in conn.execute(
                text("SELECT leg, order_type FROM orders WHERE position_id = :p ORDER BY exit_seq"),
                {"p": position_id},
            )
        ]


def flat(p: float) -> Callable[[int], float]:
    return lambda i: p


def busy(i: int) -> int:
    return 20_000


@pytest.mark.req("FR-08", "FR-06", "FR-07")
async def test_target_exit_by_modifying_the_stop(db: Engine, settings: Settings) -> None:
    s = Scripted(Side.LONG, {30: proposal(Side.LONG, target=101.0)})
    run_id, summary = await replay(
        db, settings, s, bars(lambda i: 100.0 if i < 60 else 101.5, busy)
    )
    assert summary["approved"] == 1
    assert summary["exits"] == {"target": 1}
    (pos,) = positions(db, run_id)
    assert pos.state == "CLOSED"
    assert pos.max_entered_qty == 333
    assert pos.net_pnl > 0
    assert legs(db, pos.id) == [("ENTRY", "LIMIT"), ("STOP", "LIMIT")]  # stop became the exit


def _clamp_alerts(db: Engine) -> int:
    with db.begin() as conn:
        return int(
            conn.execute(
                text(
                    "SELECT count(*) FROM alerts_outbox a JOIN events e ON e.id = a.event_id"
                    " WHERE e.type = 'ORDER_PRICE_CLAMPED'"
                )
            ).scalar_one()
        )


@pytest.mark.req("A-DAY-END", "FR-09")
async def test_stop_limit_outside_a_fixed_band_is_clamped_and_still_exits(
    db: Engine, settings: Settings
) -> None:
    # Band low 98.973 is off the tick grid; the stop-limit (98.5) lies below it.
    fixed = universe(98.973, 110.0, fixed=True)
    before = _clamp_alerts(db)
    s = Scripted(Side.LONG, {30: proposal(Side.LONG)})
    run_id, summary = await replay(db, settings, s, bars(flat(100.0), busy), fixed)
    assert summary["exits"] == {"flatten": 1}
    assert positions(db, run_id)[0].state == "CLOSED"
    assert _clamp_alerts(db) > before


@pytest.mark.req("A-DAY-END", "FR-09")
async def test_dynamic_band_never_rejects_or_traps_a_stop(db: Engine, settings: Settings) -> None:
    # "No Band" stock: the +-10% estimate (here tight, 99.5 to 100.5) is not an exchange limit.
    dynamic = universe(99.5, 100.5, fixed=False)
    before = _clamp_alerts(db)
    s = Scripted(Side.LONG, {30: proposal(Side.LONG)})
    run_id, _ = await replay(
        db, settings, s, bars(lambda i: 100.0 if i < 60 else 98.0, busy), dynamic
    )
    assert positions(db, run_id)[0].state == "CLOSED"
    assert positions(db, run_id)[0].net_qty == 0
    assert _clamp_alerts(db) == before


@pytest.mark.req("A-DAY-END", "FR-09")
async def test_time_exit_and_flatten(db: Engine, settings: Settings) -> None:
    timed = Scripted(Side.SHORT, {30: proposal(Side.SHORT, time_exit=time(14, 50))})
    run_id, summary = await replay(db, settings, timed, bars(flat(100.0), busy))
    assert summary["exits"] == {"time": 1}
    assert positions(db, run_id)[0].state == "CLOSED"

    held = Scripted(Side.LONG, {30: proposal(Side.LONG)})  # time exit after the flatten
    run_id, summary = await replay(db, settings, held, bars(flat(100.0), busy))
    assert summary["exits"] == {"flatten": 1}
    assert summary["open_positions"] == 0
    assert positions(db, run_id)[0].state == "CLOSED"


async def test_entries_outside_the_window_and_twice_are_refused(
    db: Engine, settings: Settings
) -> None:
    # 09:15 bar closes 09:16, before the 09:20 entry window; 14:50 is after it
    s = Scripted(Side.LONG, {0: proposal(Side.LONG), 335: proposal(Side.LONG)})
    run_id, summary = await replay(db, settings, s, bars(flat(100.0), busy))
    assert summary["rejected"] == {"entry_window": 2}
    assert summary["approved"] == 0
    again = Scripted(Side.LONG, {30: proposal(Side.LONG), 31: proposal(Side.LONG)})
    run_id, summary = await replay(db, settings, again, bars(flat(100.0), busy))
    assert summary["rejected"] == {"one_per_day": 1}
    assert summary["approved"] == 1
    with db.begin() as conn:
        decisions = conn.execute(
            text(
                "SELECT d.decision, d.reason FROM risk_decisions d JOIN signals s"
                " ON s.id = d.signal_id WHERE s.run_id = :r ORDER BY s.created_at"
            ),
            {"r": run_id},
        ).all()
    assert [tuple(d) for d in decisions] == [("APPROVED", None), ("REJECTED", "one_per_day")]


@pytest.mark.req("A-DAY-END", "FR-09", "FR-14")
async def test_unfillable_position_escalates_and_blocks_the_next_session(
    db: Engine, settings: Settings
) -> None:
    def volume(i: int) -> int:
        return 20_000 if i < 354 else 0  # nothing trades from 15:09

    s = Scripted(Side.LONG, {30: proposal(Side.LONG)})
    _run_id, summary = await replay(db, settings, s, bars(flat(100.0), volume))
    assert summary["open_positions"] == 1
    with db.begin() as conn:
        alert = conn.execute(
            text(
                "SELECT a.severity, a.body FROM alerts_outbox a JOIN events e"
                " ON e.id = a.event_id WHERE e.type = 'DAY_END_OPEN_POSITION'"
                " AND e.payload->>'mode' = 'backtest' ORDER BY a.id DESC LIMIT 1"
            )
        ).one()
    assert alert.severity == "CRITICAL"
    assert "next session blocked" in alert.body
    try:
        nxt = Scripted(Side.LONG, {30: proposal(Side.LONG)})
        result = await run_replay_day(
            db=db,
            settings=settings,
            universe=DayUniverse(DAY + timedelta(days=1), universe().members),
            events=events_from_bars(
                DAY + timedelta(days=1),
                {TOKEN: [_shift(b, 1) for b in bars(flat(100.0), busy)]},
            ),
            strategies=[nxt],
            plan=default_plan(DAY + timedelta(days=1), settings),
            index_token=None,
        )
        assert result.summary["rejected"] == {"risk:breaker": 1}
    finally:
        with db.begin() as conn:
            record_event(conn, UNBLOCK_EVENT, {"mode": "backtest"}, OPEN)


def _shift(b: Bar, days: int) -> Bar:
    return Bar(b.ts + timedelta(days=days), b.open, b.high, b.low, b.close, b.volume, b.flags)


def test_session_plan_refuses_an_early_close(settings: Settings) -> None:
    cfg = settings.config.session
    plan = plan_session(DAY, time(9, 15), time(15, 30), cfg)
    assert plan.flatten_at.time() == time(15, 10)
    assert plan.escalate_at.time() == time(15, 15)
    with pytest.raises(SessionRefused, match=r"spec v1\.1"):
        plan_session(date(2026, 9, 1), time(9, 15), time(15, 15), cfg)
    with pytest.raises(SessionRefused, match="not a trading day"):
        plan_session(DAY, None, None, cfg)


def test_synthetic_replay_needs_a_scratch_database(db_url: str) -> None:
    prod = create_db_engine(db_url.rsplit("/", 1)[0] + "/algot")
    with pytest.raises(ReplayError, match="_scratch"):
        ensure_scratch_database(prod)
    prod.dispose()


async def test_synthetic_market_replay_is_deterministic(db: Engine, settings: Settings) -> None:
    ensure_scratch_database(db)
    ds = make_dataset(SyntheticConfig(days=30, instruments=8))
    days = ds.sessions()[19:22]
    outcomes = []
    for _ in range(2):
        per_run = []
        for day in days:
            upsert_synthetic_instruments(db, ds, day)
            uni = synthetic_universe(ds, day)
            strategies = [
                ORB.make(Side.LONG, ORB.defaults),
                ORB.make(Side.SHORT, ORB.defaults),
                VWAP.make(Side.LONG, VWAP.defaults),
            ]
            result = await run_replay_day(
                db=db,
                settings=settings,
                universe=uni,
                events=synthetic_events(ds, day, [*uni.members, ds.index_token]),
                strategies=strategies,
                plan=default_plan(day, settings),
                index_token=ds.index_token,
            )
            pos = positions(db, result.run_id)
            per_run.append(
                (result.summary["approved"], [(p.state, p.max_entered_qty, p.net_pnl) for p in pos])
            )
            assert all(p.state in ("CLOSED", "FLAT") for p in pos)
        outcomes.append(per_run)
    assert outcomes[0] == outcomes[1]
    assert sum(a for a, _ in outcomes[0]) >= 1


def _cli(monkeypatch: pytest.MonkeyPatch, db_url: str, *args: str) -> int:
    from algot.cli import main

    monkeypatch.setenv("ALGOT_DATABASE_URL", db_url)
    return main(["paper", "replay", "--env", "paper", *args])


def test_cli_synthetic_replay(
    db: Engine, db_url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code = _cli(
        monkeypatch,
        db_url,
        "--synthetic",
        "--days",
        "30",
        "--day-index",
        "21",
        "--families",
        "orb",
        "--sides",
        "short",
    )
    out = capsys.readouterr().out
    assert code == 0
    assert '"run_id"' in out
    assert '"day": "2025-02-04"' in out


def test_cli_recording_replay(
    db: Engine,
    db_url: str,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with db.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO trading_calendar (trade_date, session_type, open_time, close_time)"
                " VALUES ('2026-12-14', 'NORMAL', '09:15', '15:30') ON CONFLICT DO NOTHING"
            )
        )
    rec = tmp_path / "ticks.ndjson"
    rec.write_text(
        '{"t": "2026-12-14T09:10:00+05:30", "k": "connected"}\n\n'
        '{"t": "2026-12-14T09:16:00+05:30", "k": "ticks", "b64": "AAA="}\n'
        '{"t": "2026-12-14T15:31:00+05:30", "k": "disconnected", "reason": "eod"}\n',
        encoding="utf-8",
    )
    assert _cli(monkeypatch, db_url, "--recording", str(rec), "--day", "2026-12-14") == 0
    assert '"signals": 0' in capsys.readouterr().out
    assert _cli(monkeypatch, db_url, "--recording", str(rec)) == 2
    # a day missing from trading_calendar
    assert _cli(monkeypatch, db_url, "--recording", str(rec), "--day", "2026-12-16") == 1
    assert "calendar-sync" in capsys.readouterr().out
    assert _cli(monkeypatch, db_url, "--recording", str(rec), "--day", "2040-01-02") == 1
    assert "NSE calendar file" in capsys.readouterr().out
    # 1 Sep 2026: F&O continuous trading ended at 15:15 (closing auction)
    code = _cli(monkeypatch, db_url, "--recording", str(rec), "--day", "2026-09-01")
    assert code == 1
    assert "spec v1.1" in capsys.readouterr().out
