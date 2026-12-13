"""Exit safety (D9) against PostgreSQL: modify rejected, dual exits, incidents."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import Engine, create_engine, select, text

from algot.broker.orders import OrderRequest
from algot.oms import incident as inc_mod
from algot.oms.audit import audit
from algot.oms.incident import IncidentBook
from algot.persistence.models import Event, table_of
from tests.integration.test_oms_db import TOKEN, Harness, db  # noqa: F401 - db is a fixture

pytestmark = pytest.mark.db


@pytest.fixture(autouse=True)
def _settle_alerts(migrated_db: Engine):  # type: ignore[no-untyped-def]
    """Incident alerts are real outbox rows; settle them so other tests' senders ignore them."""
    yield
    with migrated_db.begin() as conn:
        conn.execute(text("UPDATE alerts_outbox SET status = 'SENT' WHERE status = 'PENDING'"))


@pytest.mark.req("A-EXIT-PRICING")
async def test_rejected_modify_is_replaced_by_a_fresh_exit_order(db: Engine) -> None:  # noqa: F811
    h = Harness(db)
    h.tick("100", 0)
    pid = await h.enter(qty=10)
    h.tick("100", 1000)
    await h.oms.sync()
    assert h.position(pid).state == "PROTECTED"

    h.broker.fail_modify = "reject"
    await h.oms.exit_position(pid, Decimal("99"), "flatten")
    live = [o for o in h.orders(pid) if o.leg in ("STOP", "FLATTEN") and o.state.live]
    assert len(live) == 1  # still one exit-side order
    assert live[0].leg == "FLATTEN"
    assert live[0].limit_price == Decimal("99")
    stop = next(o for o in h.orders(pid) if o.leg == "STOP")
    assert stop.state.terminal

    h.tick("99.5", 1000)
    await h.oms.sync()
    pos = h.position(pid)
    assert (pos.state, pos.net_qty) == ("CLOSED", 0)


# ====================================================================== dual exit, incidents

EVENTS = table_of(Event)


def _events(db: Engine, run: object, type_: str) -> list[dict[str, object]]:  # noqa: F811
    with db.begin() as conn:
        rows = conn.execute(
            select(EVENTS.c.payload)
            .where(EVENTS.c.type == type_, EVENTS.c.payload["run_id"].as_string() == str(run))
            .order_by(EVENTS.c.id)
        ).all()
    return [r[0] for r in rows]


async def _double_exit(h: Harness, qty: int = 10) -> object:
    """A protected long whose stop and a second exit are both placed, then both fill."""
    h.oms.emergency_limit = lambda token, buy: Decimal("101") if buy else Decimal("95")
    h.tick("100", 0)
    pid = await h.enter(qty=qty)
    h.tick("100", 1000)
    await h.oms.sync()
    assert h.position(pid).state == "PROTECTED"
    await h.oms.exit_position(pid, Decimal("99"), "target")  # the stop becomes a limit sell
    pos = h.position(pid)
    # a second exit-side order the engine lost track of (outside the one-live-exit index)
    async with h.oms._lock:
        await h.oms._place_exit_order(
            pid,
            pos,
            leg="EXCESS_FLATTEN",
            order_type="LIMIT",
            limit=Decimal("98"),
            trigger=None,
            qty=qty,
        )
    return pid


@pytest.mark.req("A-DUAL-EXIT")
async def test_double_exit_is_reversed_and_flattened_from_the_broker_net(db: Engine) -> None:  # noqa: F811
    h = Harness(db)
    pid = await _double_exit(h)
    h.tick("99.5", 5000)  # both exits fill
    await h.oms.sync()  # one pass: sees REVERSED, places the excess order
    pos = h.position(pid)
    assert pos.net_qty == -10
    assert pos.state == "REVERSED"
    assert h.oms.incidents.for_position(pid) is not None
    excess = [o for o in h.orders(pid) if o.leg == "EXCESS_FLATTEN" and o.state.live]
    assert [(o.state.qty, o.limit_price) for o in excess] == [(10, Decimal("101"))]
    (opened,) = _events(db, h.run, "INCIDENT_OPENED")
    assert opened["kind"] == "REVERSED"

    h.tick("100", 5000)  # the excess buy fills
    await h.oms.sync()
    pos = h.position(pid)
    assert (pos.state, pos.net_qty) == ("CLOSED", 0)
    assert (await h.paper.net_positions()).get(TOKEN, 0) == 0
    actions = _events(db, h.run, "INCIDENT_ACTION")
    assert actions[0]["action"] == "EXCESS_FLATTEN"
    assert actions[0]["broker_net"] == -10
    assert float(str(actions[0]["seconds_since_opened"])) <= 1  # flatten within 1 s


@pytest.mark.req("A-DUAL-EXIT")
async def test_partial_excess_fill_is_resized_from_the_broker(db: Engine) -> None:  # noqa: F811
    h = Harness(db)
    pid = await _double_exit(h)
    h.tick("99.5", 5000)
    await h.oms.sync()
    h.tick("100", 50)  # 10% of 50: five shares of the excess buy
    await h.oms.sync()
    pos = h.position(pid)
    assert pos.net_qty == -5
    live = [o for o in h.orders(pid) if o.leg == "EXCESS_FLATTEN" and o.state.live]
    assert sum(o.state.qty - o.state.filled_qty for o in live) == 5
    h.tick("100", 5000)
    await h.oms.sync()
    assert h.position(pid).state == "CLOSED"


@pytest.mark.req("A-DUAL-EXIT")
async def test_unknown_cancel_is_dual_exit_risk_and_places_no_second_exit(db: Engine) -> None:  # noqa: F811
    h = Harness(db)
    h.tick("100", 0)
    pid = await h.enter(qty=10)
    h.tick("100", 1000)
    await h.oms.sync()
    stop = next(o for o in h.orders(pid) if o.leg == "STOP")
    h.broker.fail_cancel = "lost_after"  # the cancel went through, its answer was lost
    async with h.oms._lock:
        assert await h.oms._action(stop, "CANCEL") == "UNKNOWN"
        await h.oms._maintain(pid)
    assert h.position(pid).state == "DUAL_EXIT_RISK"
    assert h.oms.incidents.for_position(pid) is not None
    exits = [o for o in h.orders(pid) if o.leg in ("STOP", "FLATTEN", "EMERGENCY_EXIT")]
    assert len(exits) == 1  # still one exit-side order; none added while in doubt


@pytest.mark.req("A-DUAL-EXIT")
async def test_excess_flatten_gives_up_after_three_attempts(db: Engine) -> None:  # noqa: F811
    h = Harness(db)
    pid = await _double_exit(h)
    h.oms.emergency_limit = lambda token, buy: Decimal("101")

    h.tick("99.5", 5000)
    await h.oms.sync()
    assert h.position(pid).state == "REVERSED"
    # the excess order is live; cancel it at the broker repeatedly so each pass must re-place
    for _ in range(4):
        for o in h.orders(pid):
            if o.leg == "EXCESS_FLATTEN" and o.state.live and o.state.broker_order_id:
                await h.paper.cancel(o.state.broker_order_id)
        await h.oms.sync()
    assert len([o for o in h.orders(pid) if o.leg == "EXCESS_FLATTEN"]) <= 1 + 3
    assert _events(db, h.run, "INCIDENT_NEEDS_OPERATOR")


@pytest.mark.req("A-INCIDENT")
async def test_incident_sizes_the_exit_from_broker_net_after_stop_unknown(db: Engine) -> None:  # noqa: F811
    h = Harness(db)
    h.tick("100", 0)
    pid = await h.enter(qty=10)
    h.tick("100", 1000)
    await h.oms.sync()
    assert h.position(pid).state == "PROTECTED"
    # Our books say 10 held. The broker says 6: a stop fill of 4 whose report was lost.
    await h.paper.place(
        OrderRequest(
            tag="X-lost-fill",
            exchange="NSE",
            tradingsymbol="RELIANCE",
            instrument_token=TOKEN,
            transaction_type="SELL",
            order_type="LIMIT",
            qty=4,
            limit_price=Decimal("90"),
        )
    )
    h.tick("100", 2000)
    assert (await h.paper.net_positions())[TOKEN] == 6
    pos = h.position(pid)
    assert pos.net_qty == 10
    assert await h.oms._incident_qty(pos) == 10
    h.oms.incidents.open(pid, "STOP_UNKNOWN", {})
    assert await h.oms._incident_qty(pos) == 6
    (act,) = _events(db, h.run, "INCIDENT_ACTION")
    assert (act["action"], act["db_qty"], act["broker_qty"]) == ("SIZED_FROM_BROKER", 10, 6)


def test_closure_needs_two_clean_reconciliations_five_seconds_apart() -> None:
    t0 = h_now = datetime(2026, 12, 14, 9, 45, tzinfo=UTC)
    c = inc_mod.Closure()
    c = inc_mod.advance_closure(c, clean=True, now=t0)
    assert (c.clean, c.closed) == (1, False)
    c = inc_mod.advance_closure(c, clean=True, now=h_now + timedelta(seconds=4))
    assert (c.clean, c.closed) == (1, False)  # too soon: does not count
    c = inc_mod.advance_closure(c, clean=False, now=h_now + timedelta(seconds=6))
    assert c.clean == 0  # a dirty one starts over
    c = inc_mod.advance_closure(c, clean=True, now=h_now + timedelta(seconds=7))
    c = inc_mod.advance_closure(c, clean=True, now=h_now + timedelta(seconds=12))
    assert c.closed


def test_excess_and_remainder_sizing() -> None:
    assert inc_mod.excess_order(intended_long=True, broker_net=-7) == ("BUY", 7)
    assert inc_mod.excess_order(intended_long=False, broker_net=7) == ("SELL", 7)
    assert inc_mod.excess_order(intended_long=True, broker_net=0) is None
    assert inc_mod.excess_order(intended_long=True, broker_net=3) is None
    assert inc_mod.remainder_qty(intended_long=True, broker_net=6) == 6
    assert inc_mod.remainder_qty(intended_long=False, broker_net=-6) == 6
    assert inc_mod.remainder_qty(intended_long=True, broker_net=-6) == 0


@pytest.mark.req("A-INCIDENT")
async def test_incident_closes_only_after_two_clean_reconciliations_and_survives_restart(
    db: Engine,  # noqa: F811
) -> None:
    h = Harness(db)
    pid = await _double_exit(h)
    h.tick("99.5", 5000)
    await h.oms.sync()
    h.tick("100", 5000)
    await h.oms.sync()
    assert h.position(pid).state == "CLOSED"
    assert h.oms.incidents.has_open()  # flat is not closed: reconciliations decide

    def resolved(p: object) -> bool:
        return h.oms.incident_resolved(p)  # type: ignore[arg-type]

    h.oms.incidents.reconciliation(clean=True, resolved=resolved)
    # restart: a new book rebuilds the incident and its progress from the event log
    reborn = IncidentBook(db, h.run, lambda: h.now)
    assert reborn.open_ids() == h.oms.incidents.open_ids()
    inc = reborn.for_position(pid)
    assert inc is not None
    assert inc.closure.clean == 1
    h.now += timedelta(seconds=2)
    assert reborn.reconciliation(clean=True, resolved=resolved) == []  # 2 s: too soon
    h.now += timedelta(seconds=5)
    assert len(reborn.reconciliation(clean=True, resolved=resolved)) == 1
    assert not reborn.has_open()
    assert _events(db, h.run, "INCIDENT_CLOSED")
    again = IncidentBook(db, h.run, lambda: h.now)
    assert not again.has_open()  # closed incidents stay closed after a restart


def test_a_failing_audit_write_never_raises() -> None:
    dead = create_engine("postgresql+psycopg://nobody:x@127.0.0.1:1/none")
    assert audit(dead, "INCIDENT_ACTION", {"run_id": "x"}, lambda: datetime.now(UTC)) is None
