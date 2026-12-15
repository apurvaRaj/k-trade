"""Alerts outbox sender, reconciliation and restart identity against PostgreSQL (M4c)."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import Engine, select, text

from algot.alerts.outbox import OUTBOX, event_with_alert
from algot.alerts.sender import (
    AlertSender,
    ChannelError,
    LogChannel,
    OutgoingAlert,
    TelegramChannel,
    channel_from_settings,
)
from algot.broker.orders import BrokerTrade, OrderRequest
from algot.broker.paper import PaperBroker
from algot.oms import store
from algot.oms.manager import InstrumentRef, OrderManager
from algot.oms.reconcile import reconcile
from algot.persistence.models import Order, OrderEvent, Reconciliation, table_of
from algot.settings import OmsConfig
from tests.integration.test_oms_db import TOKEN, TS, Harness

pytestmark = pytest.mark.db


# Senders run "later" than any row's created time. The outbox's next_attempt_at defaults to
# the database's now(), so a clock pinned near TS stopped seeing new rows once real time passed
# it (CI on main failed from 15 Dec 2026).
LATER = datetime(2100, 1, 1, tzinfo=UTC)


@pytest.fixture
def db(migrated_db: Engine) -> Engine:
    with migrated_db.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO instruments (instrument_token, exchange, tradingsymbol,"
                " instrument_type, segment, tick_size, lot_size, valid_from) VALUES"
                " (:t, 'NSE', 'RELIANCE', 'EQ', 'NSE', 0.05, 1, '2020-01-01')"
                " ON CONFLICT DO NOTHING"
            ),
            {"t": TOKEN},
        )
    return migrated_db


async def _no_gate() -> None:
    return None


class Recorder:
    name = "test"

    def __init__(self, fail: int = 0, exc: type[Exception] = ChannelError) -> None:
        self.fail = fail
        self.exc = exc
        self.sent: list[str] = []

    async def send(self, alert: OutgoingAlert) -> None:
        if self.fail:
            self.fail -= 1
            raise self.exc("down")
        self.sent.append(alert.body)


def _alert(db: Engine, body: str) -> int:
    with db.begin() as conn:
        event_with_alert(conn, "TEST_ALERT", {}, TS, severity="WARNING", body=body)
        return int(conn.execute(select(OUTBOX.c.id).where(OUTBOX.c.body == body)).scalar_one())


def _row(db: Engine, alert_id: int) -> dict[str, object]:
    with db.begin() as conn:
        return dict(conn.execute(select(OUTBOX).where(OUTBOX.c.id == alert_id)).mappings().one())


@pytest.mark.req("FR-14", "NFR-05")
async def test_outbox_retries_with_backoff_then_sends(db: Engine) -> None:
    body = f"retry {uuid.uuid4()}"
    aid = _alert(db, body)
    now = [LATER + timedelta(days=1)]
    channel = Recorder(fail=2)
    sender = AlertSender(
        db, channel, now=lambda: now[0], backoff_seconds=5, max_attempts=5, batch=10_000
    )
    await sender.send_due()  # fails: the engine is not affected, the row waits 5 s
    row = _row(db, aid)
    assert (row["status"], row["attempts"], row["last_error"]) == ("PENDING", 1, "down")
    assert row["next_attempt_at"] == now[0] + timedelta(seconds=5)
    assert body not in [a.body for a in sender._due()]  # not due yet
    now[0] += timedelta(seconds=5)
    await sender.send_due()  # fails again: 10 s
    assert _row(db, aid)["next_attempt_at"] == now[0] + timedelta(seconds=10)
    now[0] += timedelta(seconds=10)
    await sender.send_due()
    row = _row(db, aid)
    assert (row["status"], row["attempts"]) == ("SENT", 3)
    assert channel.sent.count(body) == 1


@pytest.mark.req("FR-14")
async def test_alert_exists_only_after_its_cause_commits(db: Engine) -> None:
    body = f"rolled back {uuid.uuid4()}"

    def cause_fails() -> None:
        with db.begin() as conn:
            event_with_alert(conn, "TEST_ALERT", {}, TS, severity="CRITICAL", body=body)
            raise RuntimeError("cause failed")

    with pytest.raises(RuntimeError):
        cause_fails()
    channel = Recorder()
    await AlertSender(db, channel, now=lambda: LATER + timedelta(days=2), batch=10_000).send_due()
    assert body not in channel.sent


@pytest.mark.req("NFR-05")
async def test_broken_channel_fails_the_alert_not_the_engine(db: Engine) -> None:
    aid = _alert(db, f"broken {uuid.uuid4()}")
    channel = Recorder(fail=99, exc=ValueError)  # an unexpected error in the channel
    now = [LATER + timedelta(days=3)]
    sender = AlertSender(
        db, channel, now=lambda: now[0], max_attempts=2, backoff_seconds=1, batch=10_000
    )
    await sender.send_due()
    now[0] += timedelta(seconds=1)
    await sender.send_due()
    row = _row(db, aid)
    assert (row["status"], row["attempts"], row["last_error"]) == ("FAILED", 2, "ValueError")


async def test_telegram_channel_posts_and_reports_status_only() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200 if len(seen) == 1 else 401)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    ch = TelegramChannel("123:SECRET", "42", client=client)
    await ch.send(OutgoingAlert(1, "CRITICAL", "kill", 0))
    assert seen[0]["chat_id"] == "42"
    assert "kill" in str(seen[0]["text"])
    with pytest.raises(ChannelError) as err:
        await ch.send(OutgoingAlert(2, "INFO", "x", 0))
    assert "SECRET" not in str(err.value)
    await ch.aclose()
    assert isinstance(channel_from_settings(None, "42"), LogChannel)
    assert isinstance(channel_from_settings("t", "42"), TelegramChannel)


# ---------------------------------------------------------------- reconciliation


def _recs(db: Engine, run: uuid.UUID) -> list[tuple[str, str]]:
    r = table_of(Reconciliation)
    with db.begin() as conn:
        rows = conn.execute(
            select(r.c.trigger, r.c.outcome).where(r.c.run_id == run).order_by(r.c.started_at)
        ).all()
    return [(a, b) for a, b in rows]


@pytest.mark.req("FR-11")
async def test_reconciliation_clean_then_resolves_a_missed_fill(db: Engine) -> None:
    h = Harness(db)
    h.tick("100", 0)
    pid = await h.enter(qty=10)
    r = await reconcile(db, h.broker, h.oms, trigger="startup", now=lambda: h.now)
    assert r.outcome == "CLEAN"
    h.tick("100", 1000)  # the entry fills at the broker; the engine has not synced
    r = await reconcile(db, h.broker, h.oms, trigger="minute", now=lambda: h.now)
    assert r.outcome == "RESOLVED"
    assert r.details["recorded_trades"] == 1
    assert h.position(pid).net_qty == 10
    r = await reconcile(db, h.broker, h.oms, trigger="eod", now=lambda: h.now)
    assert r.outcome == "CLEAN"
    assert _recs(db, h.run) == [("startup", "CLEAN"), ("minute", "RESOLVED"), ("eod", "CLEAN")]


@pytest.mark.req("FR-11", "A-ACCOUNT")
async def test_foreign_position_is_a_mismatch_and_flags_the_account(db: Engine) -> None:
    h = Harness(db)
    h.tick("100", 0)
    # someone else's order in the account (a manual trade, another app)
    await h.paper.place(
        OrderRequest(
            tag="SMANUAL" + uuid.uuid4().hex[:8].upper().replace("0", "A").replace("1", "B"),
            exchange="NSE",
            tradingsymbol="RELIANCE",
            instrument_token=TOKEN,
            transaction_type="BUY",
            order_type="LIMIT",
            qty=5,
            limit_price=Decimal("101"),
        )
    )
    h.tick("100", 1000)
    r = await reconcile(db, h.broker, h.oms, trigger="minute", now=lambda: h.now)
    assert r.outcome == "MISMATCH"
    assert r.foreign
    assert r.details["foreign_positions"] == [TOKEN]
    with db.begin() as conn:
        n = conn.execute(
            text(
                "SELECT count(*) FROM alerts_outbox a JOIN events e ON e.id = a.event_id"
                " WHERE e.type = 'RECONCILIATION_MISMATCH' AND e.payload->>'run_id' = :r"
                " AND a.severity = 'CRITICAL'"
            ),
            {"r": str(h.run)},
        ).scalar_one()
    assert n == 1


@pytest.mark.req("FR-11")
async def test_position_the_broker_does_not_have_is_a_mismatch(db: Engine) -> None:
    h = Harness(db)
    h.tick("100", 0)
    pid = await h.enter(qty=10)
    h.tick("100", 1000)
    await h.oms.sync()
    assert h.position(pid).net_qty == 10
    # the broker loses the trade (a broker-side bust, or a bug): internal 10, broker 0
    h.paper._trades.clear()
    r = await reconcile(db, h.broker, h.oms, trigger="minute", now=lambda: h.now)
    assert r.outcome == "MISMATCH"
    assert r.details["position_mismatch"] == {str(TOKEN): [0, 10]}
    assert not r.foreign


@pytest.mark.req("FR-10", "NFR-02", "NFR-04")
async def test_restart_mid_submit_never_resubmits(db: Engine) -> None:
    """Crash after the intent committed, before the place call returned: the restarted engine
    finds nothing by tag, keeps the order live as UNKNOWN (entries blocked) and never places
    the same entry again."""
    h = Harness(db)
    h.tick("100", 0)
    h.gate_fails = True  # the engine dies between the intent commit and the broker call
    with pytest.raises(Exception, match="lost"):
        await h.enter(qty=10)
    orders = table_of(Order)
    with db.begin() as conn:
        (row,) = conn.execute(select(orders).where(orders.c.run_id == h.run)).all()
    assert row.submission == "PENDING_SUBMIT"

    # restart: a fresh paper exchange rebuilt from the database, a new order manager
    paper = PaperBroker(tick_sizes={TOKEN: Decimal("0.05")}, now=lambda: h.now)
    with db.begin() as conn:
        bo, bt = store.broker_view(conn, h.run)
    paper.restore(bo, bt)
    oms = OrderManager(
        db,
        paper,
        run_id=h.run,
        config_version_id=h.cv,
        instruments={TOKEN: InstrumentRef(TOKEN, "NSE", "RELIANCE", Decimal("0.05"))},
        oms=OmsConfig(unknown_lookup_attempts=1),
        gate=_no_gate,
        now=lambda: h.now,
    )
    r = await reconcile(db, paper, oms, trigger="startup", now=lambda: h.now)
    assert r.outcome == "CLEAN"
    assert r.details["unresolved_orders"] == [row.tag]
    with db.begin() as conn:
        assert store.load_order(conn, row.id).state.submission == "UNKNOWN"
        assert (
            store.measure_exposure(conn, run_id=h.run, day_start=TS - timedelta(hours=5))[
                "unknown_orders"
            ]
            == 1
        )
        events = (
            conn.execute(
                select(table_of(OrderEvent).c.event_type)
                .where(table_of(OrderEvent).c.order_id == row.id)
                .order_by(table_of(OrderEvent).c.id)
            )
            .scalars()
            .all()
        )
    assert events == ["INTENT", "RESTART_UNRESOLVED"]
    # the strategy proposes the same signal again after the restart: no second order
    again = await oms.open_entry(
        proposal=h.proposal(), qty=10, strategy_version=h.sv, risk_decision_id=None
    )
    assert again == row.position_id
    assert await paper.orders() == []


@pytest.mark.req("NFR-04")
async def test_paper_exchange_is_rebuilt_from_the_database(db: Engine) -> None:
    h = Harness(db)
    h.tick("100", 0)
    pid = await h.enter(qty=10)
    h.tick("100", 1000)
    await h.oms.sync()  # filled; a protective stop is working
    with db.begin() as conn:
        bo, bt = store.broker_view(conn, h.run)
    paper = PaperBroker(tick_sizes={TOKEN: Decimal("0.05")}, now=lambda: h.now)
    paper.restore(bo, bt)
    assert await paper.net_positions() == {TOKEN: 10}
    assert {o.tag: o.status for o in await paper.orders()} == {
        o.tag: o.status for o in await h.paper.orders()
    }
    assert [t.trade_id for t in await paper.trades()] == [
        t.trade_id for t in await h.paper.trades()
    ]
    with pytest.raises(RuntimeError, match="empty"):
        paper.restore(bo, bt)
    with pytest.raises(ValueError, match="tick size"):
        PaperBroker(tick_sizes={}, now=lambda: h.now).restore(bo, [])
    # the restored stop still works: price falls through it and it fills
    oms = OrderManager(
        db,
        paper,
        run_id=h.run,
        config_version_id=h.cv,
        instruments={TOKEN: InstrumentRef(TOKEN, "NSE", "RELIANCE", Decimal("0.05"))},
        oms=OmsConfig(),
        gate=_no_gate,
        now=lambda: h.now,
    )
    h.paper = paper
    h.tick("97.95", 0)  # a fresh exchange learns the volume baseline from its first tick
    h.tick("97.95", 2000)
    await oms.sync()
    assert h.position(pid).state == "CLOSED"
    trade: BrokerTrade = (await paper.trades())[-1]
    assert trade.transaction_type == "SELL"
