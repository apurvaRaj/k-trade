"""OMS against PostgreSQL with the paper broker (M4a).

Covers the order intent before the broker call, unknown outcomes, retry identity, partial
fills and stop resizing, exits by modifying the stop, the modification cap, positions from
executions, exposure with UNKNOWN orders, the daily ledger and the venture latch.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import Engine, func, select, text
from sqlalchemy.exc import IntegrityError

from algot.broker.marketdata import FeedTick, FeedTicks
from algot.broker.orders import (
    BrokerOrder,
    BrokerRejected,
    BrokerTrade,
    BrokerUnavailable,
    ModifyRequest,
    OrderRequest,
    OutcomeUnknown,
)
from algot.broker.paper import PaperBroker
from algot.domain.types import EntryProposal, Side
from algot.engine.lock import LockLostError
from algot.oms import store
from algot.oms.ids import exit_tag
from algot.oms.manager import InstrumentRef, OrderManager
from algot.persistence.models import Execution, Order, OrderEvent, table_of
from algot.risk.pretrade import (
    EngineFlags,
    Exposure,
    RuntimeLimits,
    pretrade_check,
    venture_loss,
    venture_stop_breached,
)
from algot.settings import OmsConfig, Settings

pytestmark = pytest.mark.db

TOKEN = 738561
TS = datetime(2026, 12, 14, 4, 0, tzinfo=UTC)
DAY_START = datetime(2026, 12, 13, 18, 30, tzinfo=UTC)  # 14 Dec 00:00 IST
DAY_END = datetime(2026, 12, 14, 18, 30, tzinfo=UTC)
ORDERS = table_of(Order)


class FlakyBroker:
    """Wraps the paper broker and injects failures on the next place/modify/cancel."""

    def __init__(self, inner: PaperBroker) -> None:
        self.inner = inner
        self.fail_place: str | None = None  # "lost_after" (placed, answer lost), "lost", "down"
        self.fail_modify: str | None = None
        self.fail_cancel: str | None = None
        self.place_calls = 0

    async def place(self, req: OrderRequest) -> str:
        self.place_calls += 1
        mode, self.fail_place = self.fail_place, None
        if mode == "down":
            raise BrokerUnavailable("connection refused")
        if mode == "lost":
            raise OutcomeUnknown("timeout")
        oid = await self.inner.place(req)
        if mode == "lost_after":
            raise OutcomeUnknown("response lost")
        return oid

    async def modify(self, broker_order_id: str, req: ModifyRequest) -> None:
        mode, self.fail_modify = self.fail_modify, None
        if mode == "reject":
            raise BrokerRejected("modification refused")
        if mode == "lost_after":
            await self.inner.modify(broker_order_id, req)
            raise OutcomeUnknown("response lost")
        await self.inner.modify(broker_order_id, req)

    async def cancel(self, broker_order_id: str) -> None:
        mode, self.fail_cancel = self.fail_cancel, None
        await self.inner.cancel(broker_order_id)
        if mode == "lost_after":
            raise OutcomeUnknown("response lost")

    async def orders(self) -> Sequence[BrokerOrder]:
        return await self.inner.orders()

    async def trades(self) -> Sequence[BrokerTrade]:
        return await self.inner.trades()

    async def net_positions(self) -> dict[int, int]:
        return await self.inner.net_positions()


@pytest.fixture
def db(migrated_db: Engine) -> Iterator[Engine]:
    with migrated_db.begin() as conn:
        # Audit tables are append-only, so tests share the database and scope by run id.
        conn.execute(text("DELETE FROM daily_ledger"))
        conn.execute(
            text(
                "INSERT INTO instruments (instrument_token, exchange, tradingsymbol,"
                " instrument_type, segment, tick_size, lot_size, valid_from) VALUES"
                " (:t, 'NSE', 'RELIANCE', 'EQ', 'NSE', 0.05, 1, '2020-01-01')"
                " ON CONFLICT DO NOTHING"
            ),
            {"t": TOKEN},
        )
        conn.execute(
            text(
                "INSERT INTO trading_calendar (trade_date, session_type, open_time, close_time)"
                " VALUES ('2026-12-14', 'NORMAL', '09:15', '15:30') ON CONFLICT DO NOTHING"
            )
        )
    return migrated_db


class Harness:
    def __init__(self, db: Engine, *, soft_cap: int = 20, gate_fails: bool = False) -> None:
        self.db = db
        self.now = TS
        self.cv = uuid.uuid4()
        self.run = uuid.uuid4()
        with db.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO config_versions (id, config_hash, config_text)"
                    " VALUES (:i, :h, '{}')"
                ),
                {"i": self.cv, "h": uuid.uuid4().hex},
            )
            conn.execute(
                text(
                    "INSERT INTO runs (id, mode, git_sha, config_version_id)"
                    " VALUES (:i, 'paper', 'abc', :cv)"
                ),
                {"i": self.run, "cv": self.cv},
            )
        self.paper = PaperBroker(tick_sizes={TOKEN: Decimal("0.05")}, now=lambda: self.now)
        self.broker = FlakyBroker(self.paper)
        self.gate_fails = gate_fails
        # Tags are unique across the shared test database, as across days in production.
        self.sv = f"orb-{uuid.uuid4().hex[:8]}"
        self.volume = 0
        self.oms = OrderManager(
            db,
            self.broker,
            run_id=self.run,
            config_version_id=self.cv,
            instruments={TOKEN: InstrumentRef(TOKEN, "NSE", "RELIANCE", Decimal("0.05"))},
            oms=OmsConfig(modify_soft_cap=soft_cap, unknown_lookup_attempts=2),
            gate=self._gate,
            now=lambda: self.now,
        )

    async def _gate(self) -> None:
        if self.gate_fails:
            raise LockLostError("lost")

    def tick(self, price: str, traded: int) -> None:
        self.volume += traded
        self.paper.on_ticks(
            FeedTicks(
                received_at=self.now,
                ticks=[FeedTick(TOKEN, Decimal(price), self.volume, self.now, self.now)],
                raw=b"",
            )
        )

    def proposal(self, side: Side = Side.LONG, minute: int = 0) -> EntryProposal:
        return EntryProposal(
            family="orb",
            token=TOKEN,
            side=side,
            signal_ts=TS.replace(minute=minute),
            ref_price=100.0,
            limit_price=100.1 if side is Side.LONG else 99.9,
            stop_trigger=98.0 if side is Side.LONG else 102.0,
            stop_limit=97.9 if side is Side.LONG else 102.1,
            target=None,
            time_exit=time(15, 10),
            priority=1.0,
        )

    def decide(self, p: EntryProposal, qty: int) -> uuid.UUID:
        with self.db.begin() as conn:
            sig = store.record_signal(
                conn,
                run_id=self.run,
                strategy_version=self.sv,
                instrument_token=p.token,
                bar_ts=p.signal_ts,
                side=p.side.value,
                entry=Decimal(str(p.ref_price)),
                stop=Decimal(str(p.stop_trigger)),
                target=None,
                features={"stop_limit": str(p.stop_limit)},
            )
            return store.record_decision(
                conn, signal_id=sig, approved=True, qty=qty, reason=None, checks={}
            )

    async def enter(self, qty: int = 30, side: Side = Side.LONG, minute: int = 0) -> uuid.UUID:
        p = self.proposal(side, minute)
        rd = self.decide(p, qty)
        return await self.oms.open_entry(
            proposal=p, qty=qty, strategy_version=self.sv, risk_decision_id=rd
        )

    def position(self, pid: uuid.UUID) -> store.PositionRow:
        with self.db.begin() as conn:
            return store.load_position(conn, pid)

    def orders(self, pid: uuid.UUID) -> list[store.OrderRow]:
        with self.db.begin() as conn:
            return store.position_orders(conn, pid)

    def exposure(self) -> dict[str, Any]:
        with self.db.begin() as conn:
            return store.measure_exposure(conn, run_id=self.run, day_start=DAY_START)


@pytest.mark.req("FR-08", "A-POSITION-FROM-EXECUTIONS", "A-ONE-EXIT-ORDER", "FR-15")
async def test_partial_fills_resize_the_stop_and_exit_modifies_it(db: Engine) -> None:
    h = Harness(db)
    h.tick("100", 0)
    pid = await h.enter(qty=30)
    assert h.position(pid).state == "ENTERING"
    h.tick("100", 100)  # 10 filled
    await h.oms.sync()
    pos = h.position(pid)
    assert (pos.state, pos.net_qty) == ("PROTECTED", 10)
    (entry, stop) = h.orders(pid)
    assert stop.leg == "STOP"
    assert stop.state.qty == 10
    assert stop.trigger_price == Decimal("98")
    assert stop.limit_price == Decimal("97.9")
    h.tick("100", 200)  # 20 more: entry complete
    await h.oms.sync()
    (entry, stop) = h.orders(pid)
    assert entry.state.broker_status == "COMPLETE"
    assert stop.state.qty == 30
    assert stop.state.modify_count == 1
    assert h.position(pid).avg_entry == Decimal("100.05")

    await h.oms.exit_position(pid, Decimal("101"), "target")
    (entry, stop) = h.orders(pid)
    assert stop.order_type == "LIMIT"
    assert stop.state.modify_count == 2
    assert h.position(pid).state == "EXITING"
    h.tick("101.5", 1000)
    await h.oms.sync()
    pos = h.position(pid)
    assert (pos.state, pos.net_qty) == ("CLOSED", 0)
    assert pos.net_pnl < Decimal("42")
    assert pos.net_pnl > 0
    with db.begin() as conn:
        signed = conn.execute(
            select(func.sum(table_of(Execution).c.signed_qty))
            .join(ORDERS, ORDERS.c.id == table_of(Execution).c.order_id)
            .where(ORDERS.c.position_id == pid)
        ).scalar_one()
        assert signed == 0
        events = (
            conn.execute(
                select(table_of(OrderEvent).c.event_type)
                .where(table_of(OrderEvent).c.order_id == stop.id)
                .order_by(table_of(OrderEvent).c.id)
            )
            .scalars()
            .all()
        )
        assert events[0] == "INTENT"
        assert "MODIFY_DONE" in events
        for _ in range(2):  # an upsert
            store.upsert_daily_ledger(
                conn,
                trade_date=date(2026, 12, 14),
                run_mode="paper",
                day_start=DAY_START,
                day_end=DAY_END,
                now=h.now,
            )
        ledger = conn.execute(text("SELECT trades, net_pnl_est FROM daily_ledger")).one()
        expected = conn.execute(
            text(
                "SELECT count(*), sum(net_pnl) FROM positions p JOIN runs r ON r.id = p.run_id"
                " WHERE r.mode = 'paper' AND p.state = 'CLOSED' AND p.closed_at >= :a"
                " AND p.closed_at < :b"
            ),
            {"a": DAY_START, "b": DAY_END},
        ).one()
        assert tuple(ledger) == tuple(expected)
        assert ledger[0] >= 1
    # a second sync records nothing twice
    await h.oms.sync()
    assert len(await h.paper.trades()) == 3
    with db.begin() as conn:
        assert conn.execute(select(func.count()).select_from(table_of(Execution))).scalar_one() == 3
    exp = h.exposure()
    assert exp["open_positions"] == 0
    assert exp["realised_today"] == pos.net_pnl


@pytest.mark.req("FR-10", "A-IDENTITY")
async def test_lost_place_response_keeps_identity_and_never_resubmits(db: Engine) -> None:
    h = Harness(db)
    h.tick("100", 0)
    h.broker.fail_place = "lost_after"
    pid = await h.enter(qty=10)
    (entry,) = h.orders(pid)
    assert entry.state.submission == "ACKED"
    assert entry.state.broker_order_id is not None
    # the same signal again (retry, restart): same position, no second broker order
    again = await h.oms.open_entry(
        proposal=h.proposal(), qty=10, strategy_version=h.sv, risk_decision_id=None
    )
    assert again == pid
    assert h.broker.place_calls == 1
    assert len(await h.paper.orders()) == 1


@pytest.mark.req("A-UNKNOWN-LIVE", "NFR-02")
async def test_unknown_entry_stays_live_and_blocks_entries(db: Engine, settings: Settings) -> None:
    h = Harness(db)
    h.tick("100", 0)
    h.broker.fail_place = "lost"  # nothing reached the broker, but we cannot know that
    pid = await h.enter(qty=10)
    (entry,) = h.orders(pid)
    assert entry.state.submission == "UNKNOWN"
    assert entry.state.live
    exp = h.exposure()
    assert exp["unknown_orders"] == 1
    assert exp["open_positions"] == 1
    assert exp["gross_notional"] == Decimal("1001.0")
    d = pretrade_check(
        qty=10,
        limit_price=Decimal(100),
        limits=RuntimeLimits.from_config(settings.config),
        exposure=Exposure(**exp),
        flags=EngineFlags(),
    )
    assert d.reason == "unknown_order"


@pytest.mark.req("NFR-01")
async def test_intent_is_committed_before_the_broker_call(db: Engine) -> None:
    h = Harness(db, gate_fails=True)
    h.tick("100", 0)
    with pytest.raises(LockLostError):
        await h.enter(qty=10)
    with db.begin() as conn:
        row = conn.execute(
            select(ORDERS.c.submission, ORDERS.c.tag).where(ORDERS.c.run_id == h.run)
        ).one()
    assert row.submission == "PENDING_SUBMIT"
    assert h.broker.place_calls == 0
    assert h.exposure()["gross_notional"] == Decimal("1001.0")  # still a reservation


async def test_refused_entries_end_flat(db: Engine) -> None:
    h = Harness(db)
    h.tick("100", 0)
    h.broker.fail_place = "down"
    pid = await h.enter(qty=10)
    assert h.orders(pid)[0].state.submission == "NOT_ACCEPTED"
    assert h.position(pid).state == "FLAT"
    pid2 = await h.enter(qty=10, minute=1)
    await h.oms.cancel_entry(pid2)
    assert h.position(pid2).state == "FLAT"
    assert h.exposure()["open_positions"] == 0


@pytest.mark.req("A-ONE-EXIT-ORDER")
async def test_stop_is_replaced_at_the_soft_cap(db: Engine) -> None:
    h = Harness(db, soft_cap=3)
    h.tick("100", 0)
    pid = await h.enter(qty=10, side=Side.SHORT)
    h.tick("100", 1000)
    await h.oms.sync()
    (_, stop) = h.orders(pid)
    assert stop.transaction_type == "BUY"
    assert stop.trigger_price == Decimal("102")
    for i in range(3):
        await h.oms.move_stop(pid, Decimal(101 - i), Decimal(f"{101 - i}.1"))
    (_, stop) = h.orders(pid)
    assert stop.state.modify_count == 3
    assert stop.trigger_price == Decimal("99")
    await h.oms.move_stop(pid, Decimal("98.5"), Decimal("98.6"))
    _entry, old, new = h.orders(pid)
    assert old.state.broker_status == "CANCELLED"
    assert (new.leg, new.exit_seq, new.state.modify_count) == ("STOP", 2, 0)
    assert new.trigger_price == Decimal("98.5")
    assert new.state.qty == 10
    assert h.position(pid).state == "PROTECTED"
    # price comes back up to the trailed stop: the short is stopped out in profit
    h.tick("98.5", 1000)
    await h.oms.sync()
    assert h.position(pid).state == "CLOSED"
    # moving a closed position's stop does nothing
    await h.oms.move_stop(pid, Decimal(1), Decimal(1))


async def test_exit_without_a_stop_places_a_flatten_order(db: Engine) -> None:
    h = Harness(db)
    h.tick("100", 0)
    p = h.proposal()
    pid = await h.oms.open_entry(proposal=p, qty=10, strategy_version=h.sv, risk_decision_id=None)
    h.tick("100", 1000)
    await h.oms.sync()
    pos = h.position(pid)
    assert (pos.state, pos.net_qty) == ("UNPROTECTED", 10)  # no signal: no stop prices
    await h.oms.exit_position(pid, Decimal("99"), "flatten")
    await h.oms.exit_position(pid, Decimal("98.5"), "flatten ladder step")
    (_, flat) = h.orders(pid)
    assert flat.leg == "FLATTEN"
    assert flat.limit_price == Decimal("98.5")
    h.tick("99", 1000)
    await h.oms.sync()
    assert h.position(pid).state == "CLOSED"
    await h.oms.exit_position(pid, Decimal("98"), "again")  # closed: no-op


async def test_exit_cancels_a_working_entry_and_handles_unknown_modify(db: Engine) -> None:
    h = Harness(db)
    h.tick("100", 0)
    pid = await h.enter(qty=30)
    h.tick("100", 100)
    await h.oms.sync()
    h.broker.fail_modify = "lost_after"
    await h.oms.exit_position(pid, Decimal("100"), "kill")
    entry, stop = h.orders(pid)
    assert entry.state.broker_status == "CANCELLED"
    assert entry.state.filled_qty == 10
    assert stop.state.pending_outcome == "UNKNOWN"
    with db.begin() as conn:
        assert (
            store.measure_exposure(conn, run_id=h.run, day_start=DAY_START)["unknown_orders"] == 1
        )
    await h.oms.sync()
    entry, stop = h.orders(pid)
    assert stop.state.pending_outcome is None  # settled by the broker snapshot
    assert stop.order_type == "LIMIT"
    h.tick("100.2", 1000)
    await h.oms.sync()
    assert h.position(pid).state == "CLOSED"


async def test_exit_at_the_broker_cap_cancels_and_flattens(db: Engine) -> None:
    h = Harness(db)
    h.tick("100", 0)
    pid = await h.enter(qty=10)
    h.tick("100", 1000)
    await h.oms.sync()
    (_, stop) = h.orders(pid)
    with db.begin() as conn:
        conn.execute(ORDERS.update().where(ORDERS.c.id == stop.id).values(modify_count=25))
    await h.oms.exit_position(pid, Decimal("99"), "flatten")
    _entry, old, flat = h.orders(pid)
    assert old.state.broker_status == "CANCELLED"
    assert flat.leg == "FLATTEN"


@pytest.mark.req("A-ONE-EXIT-ORDER")
def test_database_allows_one_live_exit_order_and_25_modifications(db: Engine) -> None:
    h = Harness(db)
    p = h.proposal()
    rd = h.decide(p, 10)
    with db.begin() as conn:
        pid = store.create_position(
            conn,
            run_id=h.run,
            risk_decision_id=rd,
            instrument_token=TOKEN,
            intended_side="LONG",
            opened_at=TS,
        )

    def stop(seq: int) -> uuid.UUID:
        with db.begin() as conn:
            return store.insert_order_intent(
                conn,
                req=OrderRequest(
                    exit_tag(position_id=pid, leg="STOP", exit_seq=seq),
                    "NSE",
                    "RELIANCE",
                    TOKEN,
                    "SELL",
                    "SL",
                    10,
                    Decimal(97),
                    Decimal(98),
                ),
                run_id=h.run,
                config_version_id=h.cv,
                position_id=pid,
                leg="STOP",
                exit_seq=seq,
                strategy_version=None,
                now=TS,
            )

    first = stop(1)
    with pytest.raises(IntegrityError, match="uq_orders_one_live_exit_per_position"):
        stop(2)
    with db.begin() as conn:
        conn.execute(
            ORDERS.update()
            .where(ORDERS.c.id == first)
            .values(submission="ACKED", broker_status="CANCELLED")
        )
    stop(2)
    with pytest.raises(IntegrityError, match="modify_count_within_broker_cap"), db.begin() as conn:
        conn.execute(ORDERS.update().where(ORDERS.c.id == first).values(modify_count=26))
    with db.begin() as conn:
        row = store.load_order(conn, first)
        with pytest.raises(store.StaleOrderError):
            store.save_transition(
                conn,
                replace(row, version=99),
                row.state,
                event_type="X",
                now=TS,
            )


@pytest.mark.req("FR-17")
def test_venture_latch_counts_costs_and_survives(db: Engine, settings: Settings) -> None:
    h = Harness(db)
    scope = f"paper-test-{uuid.uuid4().hex[:8]}"
    with db.begin() as conn:
        pnl_before = store.total_net_pnl(conn, ["paper"])
        costs_before = store.total_running_costs(conn)
        conn.execute(
            text(
                "INSERT INTO running_costs (incurred_on, category, amount_inr)"
                " VALUES ('2026-12-01', 'kite', 2000), ('2026-12-01', 'vps', 1500)"
            )
        )
        pid = store.create_position(
            conn,
            run_id=h.run,
            risk_decision_id=None,
            instrument_token=TOKEN,
            intended_side="LONG",
            opened_at=TS,
        )
        conn.execute(
            text("UPDATE positions SET net_pnl = -22000, state = 'CLOSED' WHERE id = :p"),
            {"p": pid},
        )
        pnl = store.total_net_pnl(conn, ["paper"]) - pnl_before
        costs = store.total_running_costs(conn) - costs_before
        loss = venture_loss(net_pnl_total=pnl, running_costs=costs)
        assert loss == Decimal(25500)
        assert venture_stop_breached(loss, RuntimeLimits.from_config(settings.config))
        assert not store.venture_latched(conn, scope)
        store.latch_venture(conn, scope=scope, loss=loss, now=TS)
        conn.execute(text("DELETE FROM running_costs"))
    with db.begin() as conn:  # a new transaction, as after a restart
        assert store.venture_latched(conn, scope)
        assert not store.venture_latched(conn, scope + "-other")
