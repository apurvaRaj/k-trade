"""Pure OMS pieces: deterministic tags, the four-field order state, positions from fills."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from algot.broker.orders import BrokerOrder, ModifyRequest, OrderRequest
from algot.oms.ids import entry_tag, exit_tag
from algot.oms.positions import Fill, book
from algot.oms.state import (
    OrderState,
    TransitionError,
    apply_snapshot,
    begin_action,
    end_action,
    on_place,
)

TAG = re.compile(r"^[ST][A-Z2-7]{1,19}$")
TS = datetime(2026, 12, 14, 4, 0, tzinfo=UTC)


def _snap(**over: object) -> BrokerOrder:
    base: dict[str, object] = {
        "broker_order_id": "B1",
        "tag": "SX",
        "instrument_token": 1,
        "transaction_type": "BUY",
        "order_type": "LIMIT",
        "status": "OPEN",
        "qty": 10,
        "filled_qty": 0,
        "limit_price": Decimal("100"),
        "trigger_price": None,
        "modifications": 0,
        "updated_at": TS,
    }
    base.update(over)
    return BrokerOrder(**base)  # type: ignore[arg-type]


@pytest.mark.req("FR-10", "A-IDENTITY")
def test_tags_are_deterministic_and_match_the_schema() -> None:
    a = entry_tag(strategy_version="orb-1", instrument_token=738561, signal_ts=TS)
    assert a == entry_tag(strategy_version="orb-1", instrument_token=738561, signal_ts=TS)
    assert a != entry_tag(strategy_version="orb-2", instrument_token=738561, signal_ts=TS)
    salted = entry_tag(strategy_version="orb-1", instrument_token=738561, signal_ts=TS, salt="r")
    assert salted != a
    pid = uuid.uuid4()
    e1 = exit_tag(position_id=pid, leg="STOP", exit_seq=1)
    assert e1 == exit_tag(position_id=pid, leg="STOP", exit_seq=1)
    assert e1 != exit_tag(position_id=pid, leg="STOP", exit_seq=2)
    t = exit_tag(position_id=pid, leg="STOP", exit_seq=1, prefix="T")
    for tag in (a, e1, t):
        assert TAG.match(tag)
        assert len(tag) == 20
    assert t.startswith("T")


def test_tag_inputs_are_checked() -> None:
    with pytest.raises(ValueError, match="timezone"):
        entry_tag(strategy_version="v", instrument_token=1, signal_ts=datetime(2026, 1, 1))  # noqa: DTZ001
    with pytest.raises(ValueError, match="prefix"):
        exit_tag(position_id=uuid.uuid4(), leg="STOP", exit_seq=1, prefix="X")
    with pytest.raises(ValueError, match="exit_seq"):
        exit_tag(position_id=uuid.uuid4(), leg="STOP", exit_seq=-1)


def test_requests_refuse_market_shapes() -> None:
    with pytest.raises(ValueError, match="trigger"):
        OrderRequest("SX", "NSE", "X", 1, "BUY", "SL", 1, Decimal(1))
    with pytest.raises(ValueError, match="trigger"):
        OrderRequest("SX", "NSE", "X", 1, "BUY", "LIMIT", 1, Decimal(1), Decimal(1))
    with pytest.raises(ValueError, match="qty"):
        OrderRequest("SX", "NSE", "X", 1, "BUY", "LIMIT", 0, Decimal(1))
    with pytest.raises(ValueError, match="limit_price"):
        OrderRequest("SX", "NSE", "X", 1, "BUY", "LIMIT", 1, Decimal(0))
    with pytest.raises(ValueError, match="trigger"):
        ModifyRequest("SL", Decimal(1))


@pytest.mark.req("A-UNKNOWN-LIVE")
def test_place_outcomes() -> None:
    s = OrderState(qty=10)
    assert s.live
    assert s.remaining == 10
    unknown = on_place(s, "UNKNOWN", None)
    assert unknown.submission == "UNKNOWN"
    assert unknown.live
    assert on_place(s, "REJECTED", None).terminal
    assert on_place(s, "UNAVAILABLE", None).submission == "NOT_ACCEPTED"
    acked = on_place(s, "ACKED", "B1")
    assert acked.broker_order_id == "B1"
    assert acked.live
    with pytest.raises(TransitionError):
        on_place(acked, "ACKED", "B2")
    with pytest.raises(TransitionError):
        on_place(s, "ACKED", None)
    found = apply_snapshot(unknown, _snap())
    assert found.submission == "ACKED"
    assert found.broker_order_id == "B1"


def test_actions_and_snapshots() -> None:
    s = on_place(OrderState(qty=10), "ACKED", "B1")
    with pytest.raises(TransitionError):
        begin_action(OrderState(qty=10), "CANCEL")
    m = begin_action(s, "MODIFY")
    assert m.modify_count == 1
    assert m.pending_outcome == "PENDING"
    with pytest.raises(TransitionError):
        begin_action(m, "CANCEL")
    # a snapshot during an in-flight call keeps the pending action
    assert apply_snapshot(m, _snap(filled_qty=3)).pending_outcome == "PENDING"
    done = end_action(m, "DONE", new_qty=12)
    assert done.pending_action == "NONE"
    assert done.qty == 12
    unknown = end_action(m, "UNKNOWN")
    assert unknown.pending_outcome == "UNKNOWN"
    settled = apply_snapshot(unknown, _snap(filled_qty=4, modifications=1))
    assert settled.pending_action == "NONE"
    assert settled.filled_qty == 4
    # filled quantity never decreases
    assert apply_snapshot(settled, _snap(filled_qty=2)).filled_qty == 4
    with pytest.raises(TransitionError):
        apply_snapshot(settled, _snap(broker_order_id="B9"))
    c = end_action(begin_action(s, "CANCEL"), "DONE")
    assert c.broker_status == "CANCELLED"
    assert c.terminal
    assert c.remaining == 0
    with pytest.raises(TransitionError):
        begin_action(c, "MODIFY")
    with pytest.raises(TransitionError):
        end_action(s, "DONE")
    assert end_action(begin_action(s, "CANCEL"), "REJECTED").broker_status is None
    cols = s.as_columns()
    assert cols["submission"] == "ACKED"


@pytest.mark.req("A-POSITION-FROM-EXECUTIONS")
def test_position_book_from_signed_fills() -> None:
    b = book(
        [
            Fill(10, Decimal("100"), Decimal("1")),
            Fill(10, Decimal("102"), Decimal("1")),
            Fill(-5, Decimal("105"), Decimal("1")),
        ],
        intended_sign=1,
    )
    assert b.net_qty == 15
    assert b.max_entered_qty == 20
    assert b.avg_entry == Decimal("101")
    assert b.realised_pnl == Decimal("20.00")
    assert b.net_pnl == Decimal("17.00")
    assert b.unrealised(Decimal("103")) == Decimal("30")
    closed = book([Fill(-4, Decimal("50")), Fill(4, Decimal("49"))], intended_sign=-1)
    assert closed.net_qty == 0
    assert closed.realised_pnl == Decimal("4.00")
    assert closed.avg_entry is None
    assert closed.unrealised(Decimal(1)) == 0
    # crossing zero: the excess opens at the fill price (REVERSED)
    rev = book([Fill(5, Decimal("10")), Fill(-8, Decimal("11"))], intended_sign=1)
    assert rev.net_qty == -3
    assert rev.avg_entry == Decimal("11")
    assert rev.realised_pnl == 5
    assert rev.max_entered_qty == 5
    with pytest.raises(ValueError, match="non-zero"):
        book([Fill(0, Decimal(1))], intended_sign=1)
    with pytest.raises(ValueError, match="intended_sign"):
        book([], intended_sign=0)
