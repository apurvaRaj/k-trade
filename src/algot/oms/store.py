"""OMS persistence: order intents, state transitions, executions, positions, exposure, ledgers.

Rules the code relies on (NFR-01, FR-10, FR-15, ADR-0015):

- An order row (PENDING_SUBMIT) and its INTENT event commit before any broker call. That row
  is the risk reservation.
- Every state change writes an ``order_events`` row in the same transaction, with optimistic
  locking on ``orders.version``.
- An execution is inserted once per broker trade id; a duplicate update is ignored, and the
  position is recomputed from all its executions (A-POSITION-FROM-EXECUTIONS).
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection, and_, func, insert, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from algot.broker.orders import BrokerOrder, BrokerStatus, BrokerTrade, OrderRequest
from algot.oms.positions import Fill, PositionBook, book
from algot.oms.state import OrderState
from algot.persistence.events import record_event
from algot.persistence.models import (
    DailyLedger,
    Event,
    Execution,
    Order,
    OrderEvent,
    Position,
    RiskDecision,
    Run,
    RunningCost,
    Signal,
    table_of,
)

ORDERS = table_of(Order)
ORDER_EVENTS = table_of(OrderEvent)
EXECUTIONS = table_of(Execution)
POSITIONS = table_of(Position)
SIGNALS = table_of(Signal)
DECISIONS = table_of(RiskDecision)
LEDGER = table_of(DailyLedger)
EVENTS = table_of(Event)
COSTS = table_of(RunningCost)

OPEN_POSITION_STATES = ("CLOSED", "FLAT")  # states that are *not* open
VENTURE_LATCH_EVENT = "VENTURE_STOP_LATCHED"


class StaleOrderError(Exception):
    """The order changed since it was read (optimistic lock)."""


@dataclass(frozen=True, slots=True)
class OrderRow:
    id: uuid.UUID
    position_id: uuid.UUID | None
    leg: str
    exit_seq: int
    tag: str
    instrument_token: int
    transaction_type: str
    order_type: str
    limit_price: Decimal
    trigger_price: Decimal | None
    version: int
    state: OrderState


def _row_to_order(r: Any) -> OrderRow:
    return OrderRow(
        id=r.id,
        position_id=r.position_id,
        leg=r.leg,
        exit_seq=r.exit_seq,
        tag=r.tag,
        instrument_token=r.instrument_token,
        transaction_type=r.transaction_type,
        order_type=r.order_type,
        limit_price=r.limit_price,
        trigger_price=r.trigger_price,
        version=r.version,
        state=OrderState(
            qty=r.qty,
            submission=r.submission,
            broker_status=r.broker_status,
            filled_qty=r.filled_qty,
            pending_action=r.pending_action,
            pending_outcome=r.pending_outcome,
            broker_order_id=r.broker_order_id,
            modify_count=r.modify_count,
        ),
    )


def _state_json(s: OrderState) -> dict[str, Any]:
    return {k: v for k, v in s.as_columns().items()}


def request_json(req: OrderRequest) -> dict[str, Any]:
    return {
        "tag": req.tag,
        "exchange": req.exchange,
        "tradingsymbol": req.tradingsymbol,
        "transaction_type": req.transaction_type,
        "order_type": req.order_type,
        "product": "MIS",
        "variety": "regular",
        "validity": "DAY",
        "quantity": req.qty,
        "price": str(req.limit_price),
        "trigger_price": None if req.trigger_price is None else str(req.trigger_price),
    }


# ---------------------------------------------------------------- signals and decisions


def record_signal(
    conn: Connection,
    *,
    run_id: uuid.UUID,
    strategy_version: str,
    instrument_token: int,
    bar_ts: datetime,
    side: str,
    entry: Decimal,
    stop: Decimal,
    target: Decimal | None,
    features: dict[str, Any],
) -> uuid.UUID:
    return uuid.UUID(
        str(
            conn.execute(
                insert(SIGNALS)
                .values(
                    run_id=run_id,
                    strategy_version=strategy_version,
                    instrument_token=instrument_token,
                    bar_ts=bar_ts,
                    side=side,
                    entry=entry,
                    stop=stop,
                    target=target,
                    features=features,
                )
                .returning(SIGNALS.c.id)
            ).scalar_one()
        )
    )


def record_decision(
    conn: Connection,
    *,
    signal_id: uuid.UUID,
    approved: bool,
    qty: int,
    reason: str | None,
    checks: dict[str, Any],
) -> uuid.UUID:
    return uuid.UUID(
        str(
            conn.execute(
                insert(DECISIONS)
                .values(
                    signal_id=signal_id,
                    decision="APPROVED" if approved else "REJECTED",
                    qty=qty if approved else 0,
                    reason=reason,
                    checks=checks,
                )
                .returning(DECISIONS.c.id)
            ).scalar_one()
        )
    )


# ---------------------------------------------------------------- positions and orders


def create_position(
    conn: Connection,
    *,
    run_id: uuid.UUID,
    risk_decision_id: uuid.UUID | None,
    instrument_token: int,
    intended_side: str,
    opened_at: datetime,
) -> uuid.UUID:
    return uuid.UUID(
        str(
            conn.execute(
                insert(POSITIONS)
                .values(
                    run_id=run_id,
                    risk_decision_id=risk_decision_id,
                    instrument_token=instrument_token,
                    intended_side=intended_side,
                    opened_at=opened_at,
                )
                .returning(POSITIONS.c.id)
            ).scalar_one()
        )
    )


def insert_order_intent(
    conn: Connection,
    *,
    req: OrderRequest,
    run_id: uuid.UUID,
    config_version_id: uuid.UUID,
    position_id: uuid.UUID | None,
    leg: str,
    exit_seq: int,
    strategy_version: str | None,
    now: datetime,
) -> uuid.UUID:
    """Write the PENDING_SUBMIT row and its INTENT event (commit before calling the broker)."""
    order_id = uuid.UUID(
        str(
            conn.execute(
                insert(ORDERS)
                .values(
                    client_order_id=req.tag,
                    run_id=run_id,
                    position_id=position_id,
                    leg=leg,
                    exit_seq=exit_seq,
                    exchange=req.exchange,
                    instrument_token=req.instrument_token,
                    tradingsymbol=req.tradingsymbol,
                    transaction_type=req.transaction_type,
                    order_type=req.order_type,
                    qty=req.qty,
                    limit_price=req.limit_price,
                    trigger_price=req.trigger_price,
                    tag=req.tag,
                    strategy_version=strategy_version,
                    config_version_id=config_version_id,
                    created_at=now,
                    updated_at=now,
                )
                .returning(ORDERS.c.id)
            ).scalar_one()
        )
    )
    conn.execute(
        insert(ORDER_EVENTS).values(
            order_id=order_id,
            event_type="INTENT",
            to_state=_state_json(OrderState(qty=req.qty)),
            request_body=request_json(req),
            received_at=now,
        )
    )
    return order_id


def load_order(conn: Connection, order_id: uuid.UUID) -> OrderRow:
    return _row_to_order(conn.execute(select(ORDERS).where(ORDERS.c.id == order_id)).one())


def find_order_by_tag(conn: Connection, tag: str) -> OrderRow | None:
    r = conn.execute(select(ORDERS).where(ORDERS.c.client_order_id == tag)).one_or_none()
    return None if r is None else _row_to_order(r)


def save_transition(
    conn: Connection,
    row: OrderRow,
    new: OrderState,
    *,
    event_type: str,
    now: datetime,
    request_body: dict[str, Any] | None = None,
    broker_payload: dict[str, Any] | None = None,
    prices: tuple[str, Decimal, Decimal | None] | None = None,
    submitted: bool = False,
) -> OrderRow:
    """Persist ``new`` for ``row`` with an order event. ``prices`` = (type, limit, trigger)
    records the new request after an accepted modify."""
    values: dict[str, Any] = {**new.as_columns(), "updated_at": now, "version": row.version + 1}
    if prices is not None:
        values.update(order_type=prices[0], limit_price=prices[1], trigger_price=prices[2])
    if submitted:
        values["submitted_at"] = now
    result = conn.execute(
        update(ORDERS)
        .where(and_(ORDERS.c.id == row.id, ORDERS.c.version == row.version))
        .values(**values)
    )
    if result.rowcount != 1:
        raise StaleOrderError(f"order {row.id} changed since version {row.version}")
    conn.execute(
        insert(ORDER_EVENTS).values(
            order_id=row.id,
            event_type=event_type,
            from_state=_state_json(row.state),
            to_state=_state_json(new),
            request_body=request_body,
            broker_payload=broker_payload,
            received_at=now,
        )
    )
    return load_order(conn, row.id)


def position_orders(conn: Connection, position_id: uuid.UUID) -> list[OrderRow]:
    rows = conn.execute(
        select(ORDERS)
        .where(ORDERS.c.position_id == position_id)
        .order_by(ORDERS.c.exit_seq, ORDERS.c.created_at)
    ).all()
    return [_row_to_order(r) for r in rows]


def next_exit_seq(conn: Connection, position_id: uuid.UUID) -> int:
    current = conn.execute(
        select(func.max(ORDERS.c.exit_seq)).where(ORDERS.c.position_id == position_id)
    ).scalar_one()
    return 1 if current is None else int(current) + 1


def run_orders(conn: Connection, run_id: uuid.UUID) -> list[OrderRow]:
    rows = conn.execute(select(ORDERS).where(ORDERS.c.run_id == run_id)).all()
    return [_row_to_order(r) for r in rows]


# ---------------------------------------------------------------- executions


def record_execution(
    conn: Connection,
    *,
    order_id: uuid.UUID,
    trade: BrokerTrade,
    charges: Decimal,
    charge_model_version: str,
    received_at: datetime,
) -> bool:
    """Insert one execution; False if this broker trade id was already recorded."""
    signed = trade.qty if trade.transaction_type == "BUY" else -trade.qty
    result = conn.execute(
        pg_insert(EXECUTIONS)
        .values(
            order_id=order_id,
            broker_trade_id=trade.trade_id,
            signed_qty=signed,
            price=trade.price,
            exchange_ts=trade.exchange_ts,
            received_at=received_at,
            charges_est=charges,
            charge_model_version=charge_model_version,
        )
        .on_conflict_do_nothing(index_elements=["broker_trade_id"])
    )
    return result.rowcount == 1


def recorded_trade_ids(conn: Connection, run_id: uuid.UUID) -> set[str]:
    rows = conn.execute(
        select(EXECUTIONS.c.broker_trade_id)
        .join(ORDERS, ORDERS.c.id == EXECUTIONS.c.order_id)
        .where(ORDERS.c.run_id == run_id)
    ).all()
    return {r[0] for r in rows}


@dataclass(frozen=True, slots=True)
class PositionRow:
    id: uuid.UUID
    run_id: uuid.UUID
    instrument_token: int
    intended_side: str
    state: str
    net_qty: int
    avg_entry: Decimal | None
    net_pnl: Decimal
    version: int


def load_position(conn: Connection, position_id: uuid.UUID) -> PositionRow:
    r = conn.execute(select(POSITIONS).where(POSITIONS.c.id == position_id)).one()
    return PositionRow(
        id=r.id,
        run_id=r.run_id,
        instrument_token=r.instrument_token,
        intended_side=r.intended_side,
        state=r.state,
        net_qty=r.net_qty,
        avg_entry=r.avg_entry,
        net_pnl=r.net_pnl,
        version=r.version,
    )


def position_book(conn: Connection, position_id: uuid.UUID, intended_side: str) -> PositionBook:
    rows = conn.execute(
        select(EXECUTIONS.c.signed_qty, EXECUTIONS.c.price, EXECUTIONS.c.charges_est)
        .join(ORDERS, ORDERS.c.id == EXECUTIONS.c.order_id)
        .where(ORDERS.c.position_id == position_id)
        .order_by(EXECUTIONS.c.exchange_ts, EXECUTIONS.c.created_at, EXECUTIONS.c.id)
    ).all()
    sign = 1 if intended_side == "LONG" else -1
    return book((Fill(r[0], r[1], r[2]) for r in rows), intended_sign=sign)


def save_position(
    conn: Connection,
    pos: PositionRow,
    b: PositionBook,
    state: str,
    *,
    now: datetime,
) -> None:
    closing = state in OPEN_POSITION_STATES and pos.state not in OPEN_POSITION_STATES
    values: dict[str, Any] = {
        "state": state,
        "net_qty": b.net_qty,
        "max_entered_qty": b.max_entered_qty,
        "avg_entry": b.avg_entry,
        "realised_pnl": b.realised_pnl,
        "charges": b.charges,
        "net_pnl": b.net_pnl,
        "version": pos.version + 1,
    }
    if closing:
        values["closed_at"] = now
    result = conn.execute(
        update(POSITIONS)
        .where(and_(POSITIONS.c.id == pos.id, POSITIONS.c.version == pos.version))
        .values(**values)
    )
    if result.rowcount != 1:
        raise StaleOrderError(f"position {pos.id} changed since version {pos.version}")


def open_position_ids(conn: Connection, run_id: uuid.UUID) -> list[uuid.UUID]:
    rows = conn.execute(
        select(POSITIONS.c.id).where(
            and_(POSITIONS.c.run_id == run_id, POSITIONS.c.state.not_in(OPEN_POSITION_STATES))
        )
    ).all()
    return [r[0] for r in rows]


def open_position_marks(conn: Connection, run_id: uuid.UUID) -> list[tuple[int, int, Decimal]]:
    """(instrument token, signed net quantity, average entry) of positions holding shares."""
    rows = conn.execute(
        select(POSITIONS.c.instrument_token, POSITIONS.c.net_qty, POSITIONS.c.avg_entry).where(
            and_(
                POSITIONS.c.run_id == run_id,
                POSITIONS.c.net_qty != 0,
                POSITIONS.c.avg_entry.is_not(None),
            )
        )
    ).all()
    return [(int(r[0]), int(r[1]), Decimal(r[2])) for r in rows]


# ---------------------------------------------------------------- exposure and ledgers


def measure_exposure(conn: Connection, *, run_id: uuid.UUID, day_start: datetime) -> dict[str, Any]:
    """Exposure for pre-trade risk. Live orders include PENDING_SUBMIT and UNKNOWN."""
    open_positions = conn.execute(
        select(func.count())
        .select_from(POSITIONS)
        .where(and_(POSITIONS.c.run_id == run_id, POSITIONS.c.state.not_in(OPEN_POSITION_STATES)))
    ).scalar_one()
    held = conn.execute(
        select(
            func.coalesce(func.sum(func.abs(POSITIONS.c.net_qty) * POSITIONS.c.avg_entry), 0)
        ).where(
            and_(
                POSITIONS.c.run_id == run_id,
                POSITIONS.c.net_qty != 0,
            )
        )
    ).scalar_one()
    live_entry = and_(
        ORDERS.c.run_id == run_id,
        ORDERS.c.leg == "ENTRY",
        or_(
            ORDERS.c.submission.in_(("PENDING_SUBMIT", "UNKNOWN")),
            and_(
                ORDERS.c.submission == "ACKED",
                or_(
                    ORDERS.c.broker_status.is_(None),
                    ORDERS.c.broker_status.in_(("OPEN", "TRIGGER_PENDING")),
                ),
            ),
        ),
    )
    working = conn.execute(
        select(
            func.coalesce(func.sum((ORDERS.c.qty - ORDERS.c.filled_qty) * ORDERS.c.limit_price), 0)
        ).where(live_entry)
    ).scalar_one()
    orders_today = conn.execute(
        select(func.count())
        .select_from(ORDERS)
        .where(and_(ORDERS.c.run_id == run_id, ORDERS.c.created_at >= day_start))
    ).scalar_one()
    unknown = conn.execute(
        select(func.count())
        .select_from(ORDERS)
        .where(
            and_(
                ORDERS.c.run_id == run_id,
                or_(ORDERS.c.submission == "UNKNOWN", ORDERS.c.pending_outcome == "UNKNOWN"),
            )
        )
    ).scalar_one()
    closed_today = conn.execute(
        select(POSITIONS.c.net_pnl)
        .where(
            and_(
                POSITIONS.c.run_id == run_id,
                POSITIONS.c.state == "CLOSED",
                POSITIONS.c.closed_at >= day_start,
            )
        )
        .order_by(POSITIONS.c.closed_at)
    ).all()
    realised = sum((Decimal(r[0]) for r in closed_today), Decimal(0))
    losses = 0
    for r in reversed(closed_today):
        if Decimal(r[0]) < 0:
            losses += 1
        else:
            break
    return {
        "open_positions": int(open_positions),
        "gross_notional": Decimal(held) + Decimal(working),
        "orders_today": int(orders_today),
        "unknown_orders": int(unknown),
        "realised_today": realised,
        "consecutive_losses": losses,
    }


def total_net_pnl(conn: Connection, run_modes: Sequence[str]) -> Decimal:
    """Net P&L of every position of these run modes (paper and live are kept apart)."""
    runs = table_of(Run)
    value = conn.execute(
        select(func.coalesce(func.sum(POSITIONS.c.net_pnl), 0))
        .join(runs, runs.c.id == POSITIONS.c.run_id)
        .where(runs.c.mode.in_(tuple(run_modes)))
    ).scalar_one()
    return Decimal(value)


def total_running_costs(conn: Connection) -> Decimal:
    return Decimal(
        conn.execute(select(func.coalesce(func.sum(COSTS.c.amount_inr), 0))).scalar_one()
    )


def venture_latched(conn: Connection, scope: str) -> bool:
    """The latch is an append-only event: once written it can never be cleared by the engine."""
    return (
        conn.execute(
            select(func.count())
            .select_from(EVENTS)
            .where(
                and_(
                    EVENTS.c.type == VENTURE_LATCH_EVENT, EVENTS.c.payload["scope"].astext == scope
                )
            )
        ).scalar_one()
        > 0
    )


def latch_venture(conn: Connection, *, scope: str, loss: Decimal, now: datetime) -> int:
    return record_event(conn, VENTURE_LATCH_EVENT, {"scope": scope, "loss_inr": str(loss)}, now)


def upsert_daily_ledger(
    conn: Connection,
    *,
    trade_date: date,
    run_mode: str,
    day_start: datetime,
    day_end: datetime,
    now: datetime,
) -> None:
    """Estimated P&L of the mode's positions closed in the day, over all its runs (an engine
    restart starts a new run). Broker and contract-note levels stay null until M5/M6."""
    runs = table_of(Run)
    row = conn.execute(
        select(
            func.count(),
            func.coalesce(func.sum(POSITIONS.c.realised_pnl), 0),
            func.coalesce(func.sum(POSITIONS.c.charges), 0),
            func.coalesce(func.sum(POSITIONS.c.net_pnl), 0),
        )
        .join(runs, runs.c.id == POSITIONS.c.run_id)
        .where(
            and_(
                runs.c.mode == run_mode,
                POSITIONS.c.state == "CLOSED",
                POSITIONS.c.closed_at >= day_start,
                POSITIONS.c.closed_at < day_end,
            )
        )
    ).one()
    values = {
        "trades": int(row[0]),
        "realised_pnl_est": Decimal(row[1]),
        "charges_est": Decimal(row[2]),
        "net_pnl_est": Decimal(row[3]),
        "updated_at": now,
    }
    stmt = pg_insert(LEDGER).values(trade_date=trade_date, run_mode=run_mode, **values)
    conn.execute(stmt.on_conflict_do_update(index_elements=["trade_date", "run_mode"], set_=values))


__all__ = [
    "VENTURE_LATCH_EVENT",
    "OrderRow",
    "PositionRow",
    "StaleOrderError",
    "create_position",
    "find_order_by_tag",
    "insert_order_intent",
    "latch_venture",
    "load_order",
    "load_position",
    "measure_exposure",
    "next_exit_seq",
    "open_position_ids",
    "open_position_marks",
    "position_book",
    "position_orders",
    "record_decision",
    "record_execution",
    "record_signal",
    "recorded_trade_ids",
    "request_json",
    "run_orders",
    "save_position",
    "save_transition",
    "total_net_pnl",
    "total_running_costs",
    "upsert_daily_ledger",
    "venture_latched",
]


# ---------------------------------------------------------------- restart


def broker_view(conn: Connection, run_id: uuid.UUID) -> tuple[list[BrokerOrder], list[BrokerTrade]]:
    """The run's acknowledged orders and executions as the broker would report them.

    Used to rebuild the in-process paper exchange after a restart (ADR-0023).
    """
    orders = conn.execute(
        select(ORDERS).where(and_(ORDERS.c.run_id == run_id, ORDERS.c.broker_order_id.is_not(None)))
    ).all()
    out_orders: list[BrokerOrder] = []
    for r in orders:
        status: BrokerStatus = r.broker_status or (
            "TRIGGER_PENDING" if r.order_type == "SL" else "OPEN"
        )
        out_orders.append(
            BrokerOrder(
                broker_order_id=r.broker_order_id,
                tag=r.tag,
                instrument_token=int(r.instrument_token),
                transaction_type=r.transaction_type,
                order_type=r.order_type,
                status=status,
                qty=int(r.qty),
                filled_qty=int(r.filled_qty),
                limit_price=Decimal(r.limit_price),
                trigger_price=None if r.trigger_price is None else Decimal(r.trigger_price),
                modifications=int(r.modify_count),
                updated_at=r.updated_at,
            )
        )
    rows = conn.execute(
        select(
            EXECUTIONS.c.broker_trade_id,
            ORDERS.c.broker_order_id,
            ORDERS.c.instrument_token,
            ORDERS.c.transaction_type,
            EXECUTIONS.c.signed_qty,
            EXECUTIONS.c.price,
            EXECUTIONS.c.exchange_ts,
        )
        .join(ORDERS, ORDERS.c.id == EXECUTIONS.c.order_id)
        .where(ORDERS.c.run_id == run_id)
        .order_by(EXECUTIONS.c.exchange_ts, EXECUTIONS.c.id)
    ).all()
    trades = [
        BrokerTrade(
            trade_id=r[0],
            broker_order_id=r[1],
            instrument_token=int(r[2]),
            transaction_type=r[3],
            qty=abs(int(r[4])),
            price=Decimal(r[5]),
            exchange_ts=r[6],
        )
        for r in rows
    ]
    return out_orders, trades


def oldest_unknown_at(conn: Connection, run_id: uuid.UUID) -> datetime | None:
    """When the oldest order still UNKNOWN (submission or last action) last changed."""
    value = conn.execute(
        select(func.min(ORDERS.c.updated_at)).where(
            and_(
                ORDERS.c.run_id == run_id,
                or_(ORDERS.c.submission == "UNKNOWN", ORDERS.c.pending_outcome == "UNKNOWN"),
            )
        )
    ).scalar_one()
    return value if isinstance(value, datetime) else None


def open_position_signals(conn: Connection, run_id: uuid.UUID) -> list[Any]:
    """Open positions of the run with the signal that opened them (restart)."""
    return list(
        conn.execute(
            select(
                POSITIONS.c.id,
                POSITIONS.c.state,
                POSITIONS.c.instrument_token,
                POSITIONS.c.intended_side,
                SIGNALS.c.bar_ts,
                SIGNALS.c.entry,
                SIGNALS.c.stop,
                SIGNALS.c.target,
                SIGNALS.c.features,
            )
            .join(DECISIONS, DECISIONS.c.id == POSITIONS.c.risk_decision_id)
            .join(SIGNALS, SIGNALS.c.id == DECISIONS.c.signal_id)
            .where(
                and_(POSITIONS.c.run_id == run_id, POSITIONS.c.state.not_in(OPEN_POSITION_STATES))
            )
        ).all()
    )


def approved_signal_keys(conn: Connection, run_id: uuid.UUID) -> set[tuple[str, int]]:
    """(family, instrument) pairs that already used their one try today (restart): every
    signal that reached sizing, approved or not, as the session counts them."""
    rows = conn.execute(
        select(SIGNALS.c.features["family"].astext, SIGNALS.c.instrument_token, DECISIONS.c.reason)
        .join(DECISIONS, DECISIONS.c.signal_id == SIGNALS.c.id)
        .where(SIGNALS.c.run_id == run_id)
    ).all()
    return {
        (str(r[0]), int(r[1]))
        for r in rows
        if r[0] is not None and (r[2] is None or str(r[2]).startswith(("sizing:", "risk:")))
    }
