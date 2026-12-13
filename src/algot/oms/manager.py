"""Order manager: entries, protective stops, exits, and syncing with the broker (M4).

The engine calls this from one task, so calls are serialised with a lock. Every broker call
is preceded by the engine's lock gate (ADR-0015) and bounded by a timeout; a timeout is an
unknown outcome, never a failure (ADR-0006).

Per position (ADR-0014, ADR-0022):

- The entry is a marketable LIMIT order. As it fills, one protective SL order covers the
  net quantity; later entry fills resize that stop.
- There is at most one live exit-side order per position (also a database index).
- Exits (target, time, flatten, kill) modify the stop into a marketable LIMIT. If the stop
  has used its modifications, or there is no stop, a FLATTEN order is placed once the old
  exit-side order is terminal.
- Moving a stop that has used ``modify_soft_cap`` modifications cancels it and places a new
  stop (next ``exit_seq``), keeping room under Kite's 25 for the exit ladder.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, TypeVar

from sqlalchemy import Engine, select

from algot.alerts.outbox import event_with_alert
from algot.broker.orders import (
    BrokerOrder,
    BrokerRejected,
    BrokerTrade,
    BrokerUnavailable,
    ModifyRequest,
    OrderBroker,
    OrderRequest,
    OutcomeUnknown,
)
from algot.domain.types import EntryProposal, Side
from algot.oms import store
from algot.oms.audit import audit
from algot.oms.ids import entry_tag, exit_tag
from algot.oms.incident import (
    INCIDENT_STATES,
    MAX_EXCESS_ATTEMPTS,
    IncidentBook,
    excess_order,
    remainder_qty,
)
from algot.oms.state import (
    ActionOutcome,
    OrderState,
    PlaceOutcome,
    apply_snapshot,
    begin_action,
    end_action,
    on_place,
)
from algot.persistence.events import record_event
from algot.persistence.models import RiskDecision, Signal, table_of
from algot.risk.costs import CostModel
from algot.settings import HARD_MAX_MODIFICATIONS, OmsConfig

log = logging.getLogger(__name__)

T = TypeVar("T")
EXIT_LEGS = ("STOP", "FLATTEN", "EMERGENCY_EXIT")
EXITING_STATES = ("EXITING", "FLATTENING")


@dataclass(frozen=True, slots=True)
class InstrumentRef:
    token: int
    exchange: str
    tradingsymbol: str
    tick: Decimal


def _dec(price: float) -> Decimal:
    return Decimal(str(round(price, 2)))


class OrderManager:
    def __init__(
        self,
        db: Engine,
        broker: OrderBroker,
        *,
        run_id: uuid.UUID,
        config_version_id: uuid.UUID,
        instruments: Mapping[int, InstrumentRef],
        oms: OmsConfig,
        gate: Callable[[], Awaitable[None]],
        now: Callable[[], datetime],
        tag_prefix: Literal["S", "T"] = "S",
        cost_model: CostModel | None = None,
        tag_salt: str = "",
        band_limits: Mapping[int, tuple[Decimal, Decimal]] | None = None,
    ) -> None:
        self.db = db
        self.broker = broker
        self.run_id = run_id
        self.config_version_id = config_version_id
        self.instruments = dict(instruments)
        self.oms = oms
        self._gate = gate
        self._now = now
        self.tag_prefix = tag_prefix
        self.tag_salt = tag_salt
        self.costs = cost_model or CostModel()
        # FIXED price bands as order limits (tick-rounded inward); see engine/bands.py.
        self.band_limits = dict(band_limits or {})
        self._lock = asyncio.Lock()
        self.incidents = IncidentBook(db, run_id, now)
        # Set by the engine: the marketable limit for an excess flatten (token, buy) -> price.
        self.emergency_limit: Callable[[int, bool], Decimal | None] | None = None

    def _clamp_price(self, token: int, price: Decimal) -> Decimal:
        """Keep an exit-side price inside the instrument's FIXED band, else the exchange would
        reject it and leave the position unprotected."""
        band = self.band_limits.get(token)
        if band is None:
            return price
        return min(max(price, band[0]), band[1])

    def _note_clamp(self, token: int, what: str, asked: Decimal, used: Decimal) -> None:
        """Record and alert a price moved into the band. Never blocks the order."""
        inst = self.instruments[token]
        try:
            with self.db.begin() as conn:
                event_with_alert(
                    conn,
                    "ORDER_PRICE_CLAMPED",
                    {"token": token, "what": what, "asked": str(asked), "used": str(used)},
                    self._now(),
                    severity="WARNING",
                    body=(
                        f"{inst.tradingsymbol}: {what} {asked} is outside the price band; "
                        f"using {used}"
                    ),
                )
        except Exception:
            log.exception("could not record a price clamp")

    # ================================================================ broker calls

    async def _call(self, fn: Callable[..., Awaitable[T]], *args: Any) -> T:
        """Gate, then call with a timeout. A timeout is an unknown outcome."""
        await self._gate()
        try:
            return await asyncio.wait_for(fn(*args), self.oms.broker_call_timeout_seconds)
        except TimeoutError as exc:
            raise OutcomeUnknown("broker call timed out") from exc

    async def _place(self, order_id: uuid.UUID, req: OrderRequest) -> OrderState:
        outcome: PlaceOutcome
        broker_id: str | None = None
        detail: str | None = None
        try:
            broker_id = await self._call(self.broker.place, req)
            outcome = "ACKED"
        except BrokerRejected as exc:
            outcome, detail = "REJECTED", str(exc)
        except BrokerUnavailable as exc:
            outcome, detail = "UNAVAILABLE", str(exc)
        except OutcomeUnknown as exc:
            outcome, detail = "UNKNOWN", str(exc)
        with self.db.begin() as conn:
            row = store.load_order(conn, order_id)
            new = on_place(row.state, outcome, broker_id)
            row = store.save_transition(
                conn,
                row,
                new,
                event_type=f"PLACE_{outcome}",
                now=self._now(),
                request_body=store.request_json(req),
                broker_payload={"message": detail} if detail else None,
                submitted=True,
            )
        if outcome == "UNKNOWN":
            await self._resolve_by_tag(order_id)
            with self.db.begin() as conn:
                return store.load_order(conn, order_id).state
        return new

    async def _action(
        self,
        row: store.OrderRow,
        action: Literal["MODIFY", "CANCEL"],
        req: ModifyRequest | None = None,
    ) -> ActionOutcome:
        with self.db.begin() as conn:
            row = store.save_transition(
                conn,
                row,
                begin_action(row.state, action),
                event_type=f"{action}_SENT",
                now=self._now(),
                request_body=None
                if req is None
                else {
                    "order_type": req.order_type,
                    "price": str(req.limit_price),
                    "trigger_price": None if req.trigger_price is None else str(req.trigger_price),
                    "quantity": req.qty,
                },
            )
        assert row.state.broker_order_id is not None  # noqa: S101 - begin_action checked it
        outcome: ActionOutcome
        detail: str | None = None
        try:
            if action == "MODIFY":
                assert req is not None  # noqa: S101 - modify always has a request
                await self._call(self.broker.modify, row.state.broker_order_id, req)
            else:
                await self._call(self.broker.cancel, row.state.broker_order_id)
            outcome = "DONE"
        except (BrokerRejected, BrokerUnavailable) as exc:
            outcome, detail = "REJECTED", str(exc)
        except OutcomeUnknown as exc:
            outcome, detail = "UNKNOWN", str(exc)
        with self.db.begin() as conn:
            row = store.load_order(conn, row.id)
            new = end_action(row.state, outcome, new_qty=None if req is None else req.qty)
            prices = None
            if outcome == "DONE" and req is not None:
                prices = (req.order_type, req.limit_price, req.trigger_price)
            store.save_transition(
                conn,
                row,
                new,
                event_type=f"{action}_{outcome}",
                now=self._now(),
                broker_payload={"message": detail} if detail else None,
                prices=prices,
            )
        return outcome

    async def _resolve_by_tag(self, order_id: uuid.UUID) -> bool:
        """Look an UNKNOWN (or never-answered PENDING_SUBMIT) order up by tag. Never re-places."""
        with self.db.begin() as conn:
            row = store.load_order(conn, order_id)
        for _ in range(self.oms.unknown_lookup_attempts):
            try:
                orders = await self.broker.orders()
            except (OutcomeUnknown, BrokerUnavailable, BrokerRejected):
                continue
            match = next((o for o in orders if o.tag == row.tag), None)
            if match is not None:
                with self.db.begin() as conn:
                    row = store.load_order(conn, order_id)
                    store.save_transition(
                        conn,
                        row,
                        apply_snapshot(row.state, match),
                        event_type="FOUND_BY_TAG",
                        now=self._now(),
                        broker_payload=_order_payload(match),
                    )
                return True
        return False

    async def resolve_by_tag(self, order_id: uuid.UUID, *, after_restart: bool = False) -> bool:
        """Look a PENDING_SUBMIT or UNKNOWN order up by tag (reconciliation). Never re-places.

        After a restart, an intent still PENDING_SUBMIT that the broker does not know may or
        may not have been sent before the crash: it becomes UNKNOWN, which keeps it live and
        blocks entries until it is settled (ADR-0006).
        """
        async with self._lock:
            found = await self._resolve_by_tag(order_id)
            if found or not after_restart:
                return found
            with self.db.begin() as conn:
                row = store.load_order(conn, order_id)
                if row.state.submission == "PENDING_SUBMIT":
                    store.save_transition(
                        conn,
                        row,
                        on_place(row.state, "UNKNOWN", None),
                        event_type="RESTART_UNRESOLVED",
                        now=self._now(),
                    )
            return False

    # ================================================================ entries

    async def open_entry(
        self,
        *,
        proposal: EntryProposal,
        qty: int,
        strategy_version: str,
        risk_decision_id: uuid.UUID | None,
    ) -> uuid.UUID:
        """Write the position and its entry intent, commit, then place. Returns the position."""
        inst = self.instruments[proposal.token]
        req = OrderRequest(
            tag=entry_tag(
                strategy_version=strategy_version,
                instrument_token=proposal.token,
                signal_ts=proposal.signal_ts,
                prefix=self.tag_prefix,
                salt=self.tag_salt,
            ),
            exchange=inst.exchange,
            tradingsymbol=inst.tradingsymbol,
            instrument_token=proposal.token,
            transaction_type="BUY" if proposal.side is Side.LONG else "SELL",
            order_type="LIMIT",
            qty=qty,
            limit_price=_dec(proposal.limit_price),
        )
        async with self._lock:
            with self.db.begin() as conn:
                existing = store.find_order_by_tag(conn, req.tag)
                if existing is not None:
                    # Same signal again (retry or restart): never a second entry (ADR-0006).
                    assert existing.position_id is not None  # noqa: S101 - entries have one
                    return existing.position_id
                position_id = store.create_position(
                    conn,
                    run_id=self.run_id,
                    risk_decision_id=risk_decision_id,
                    instrument_token=proposal.token,
                    intended_side=proposal.side.value,
                    opened_at=self._now(),
                )
                order_id = store.insert_order_intent(
                    conn,
                    req=req,
                    run_id=self.run_id,
                    config_version_id=self.config_version_id,
                    position_id=position_id,
                    leg="ENTRY",
                    exit_seq=0,
                    strategy_version=strategy_version,
                    now=self._now(),
                )
            state = await self._place(order_id, req)
            if state.terminal:
                await self._maintain(position_id)
            return position_id

    async def cancel_entry(self, position_id: uuid.UUID) -> None:
        async with self._lock:
            await self._cancel_live_entry(position_id)
            await self._maintain(position_id)

    async def _cancel_live_entry(self, position_id: uuid.UUID) -> None:
        with self.db.begin() as conn:
            orders = store.position_orders(conn, position_id)
        for row in orders:
            if (
                row.leg == "ENTRY"
                and row.state.live
                and row.state.submission == "ACKED"
                and row.state.pending_action == "NONE"
            ):
                await self._action(row, "CANCEL")

    # ================================================================ stops and exits

    async def move_stop(self, position_id: uuid.UUID, trigger: Decimal, limit: Decimal) -> None:
        """Move the protective stop; replace it instead once it used the soft cap."""
        async with self._lock:
            with self.db.begin() as conn:
                pos = store.load_position(conn, position_id)
                stop = _live_exit(store.position_orders(conn, position_id))
            if pos.state in EXITING_STATES or stop is None or stop.leg != "STOP":
                return
            if stop.state.pending_action != "NONE":
                return
            trigger_c = self._clamp_price(pos.instrument_token, trigger)
            limit_c = self._clamp_price(pos.instrument_token, limit)
            if (trigger_c, limit_c) != (trigger, limit):
                self._note_clamp(pos.instrument_token, "stop", limit, limit_c)
            trigger, limit = trigger_c, limit_c
            if stop.state.modify_count >= self.oms.modify_soft_cap:
                await self._replace_stop(position_id, stop, trigger, limit)
                return
            await self._action(
                stop,
                "MODIFY",
                ModifyRequest(order_type="SL", limit_price=limit, trigger_price=trigger),
            )

    async def _replace_stop(
        self, position_id: uuid.UUID, stop: store.OrderRow, trigger: Decimal, limit: Decimal
    ) -> None:
        outcome = await self._action(stop, "CANCEL")
        await self._sync_unlocked()
        if outcome != "DONE":
            return
        with self.db.begin() as conn:
            pos = store.load_position(conn, position_id)
            live = _live_exit(store.position_orders(conn, position_id))
        if live is None and pos.net_qty != 0:
            await self._place_exit_order(
                position_id, pos, leg="STOP", order_type="SL", limit=limit, trigger=trigger
            )
        await self._maintain(position_id)

    async def exit_position(self, position_id: uuid.UUID, limit: Decimal, reason: str) -> None:
        """Exit at a marketable ``limit`` (target, time, flatten, kill). Call again with a new
        price for the next ladder step."""
        async with self._lock:
            with self.db.begin() as conn:
                pos = store.load_position(conn, position_id)
                if pos.state in store.OPEN_POSITION_STATES:
                    return
                if pos.state not in EXITING_STATES:
                    b = store.position_book(conn, position_id, pos.intended_side)
                    store.save_position(conn, pos, b, "EXITING", now=self._now())
                    record_event(
                        conn,
                        "POSITION_EXIT",
                        {"position_id": str(position_id), "reason": reason},
                        self._now(),
                    )
            await self._cancel_live_entry(position_id)
            await self._sync_unlocked()
            with self.db.begin() as conn:
                pos = store.load_position(conn, position_id)
                exit_row = _live_exit(store.position_orders(conn, position_id))
            if pos.net_qty == 0:
                await self._maintain(position_id)
                return
            qty = await self._incident_qty(pos)  # the broker's quantity during an incident
            if qty == 0:
                await self._maintain(position_id)
                return
            new_limit = self._clamp_price(pos.instrument_token, limit)
            if new_limit != limit:
                self._note_clamp(pos.instrument_token, "exit limit", limit, new_limit)
            limit = new_limit
            if exit_row is None:
                await self._place_exit_order(
                    position_id,
                    pos,
                    leg="FLATTEN",
                    order_type="LIMIT",
                    limit=limit,
                    trigger=None,
                    qty=qty,
                )
            elif exit_row.state.pending_action == "NONE":
                outcome: ActionOutcome | None = None
                if exit_row.state.modify_count < HARD_MAX_MODIFICATIONS:
                    outcome = await self._action(
                        exit_row,
                        "MODIFY",
                        ModifyRequest(
                            order_type="LIMIT",
                            limit_price=limit,
                            qty=exit_row.state.filled_qty + qty,
                        ),
                    )
                if outcome in (None, "REJECTED"):
                    # No modifications left, or the broker refused this one (A-EXIT-PRICING):
                    # cancel, wait for the order to end, then place a fresh exit at the price.
                    # An UNKNOWN modify is not replaced: the next sync settles it first.
                    with self.db.begin() as conn:
                        exit_row = store.load_order(conn, exit_row.id)
                    if exit_row.state.live and exit_row.state.pending_action == "NONE":
                        await self._action(exit_row, "CANCEL")
                    await self._sync_unlocked()
                    with self.db.begin() as conn:
                        pos = store.load_position(conn, position_id)
                        still = _live_exit(store.position_orders(conn, position_id))
                    if still is None and pos.net_qty != 0:
                        await self._place_exit_order(
                            position_id,
                            pos,
                            leg="FLATTEN",
                            order_type="LIMIT",
                            limit=limit,
                            trigger=None,
                            qty=qty,
                        )
            await self._maintain(position_id)

    async def _place_exit_order(
        self,
        position_id: uuid.UUID,
        pos: store.PositionRow,
        *,
        leg: str,
        order_type: Literal["LIMIT", "SL"],
        limit: Decimal,
        trigger: Decimal | None,
        qty: int | None = None,
    ) -> None:
        inst = self.instruments[pos.instrument_token]
        token = pos.instrument_token
        new_limit = self._clamp_price(token, limit)
        if new_limit != limit:
            self._note_clamp(token, f"{leg} limit", limit, new_limit)
        new_trigger = trigger if trigger is None else self._clamp_price(token, trigger)
        if trigger is not None and new_trigger != trigger and new_trigger is not None:
            self._note_clamp(token, f"{leg} trigger", trigger, new_trigger)
        limit, trigger = new_limit, new_trigger
        with self.db.begin() as conn:
            seq = store.next_exit_seq(conn, position_id)
            req = OrderRequest(
                tag=exit_tag(
                    position_id=position_id, leg=leg, exit_seq=seq, prefix=self.tag_prefix
                ),
                exchange=inst.exchange,
                tradingsymbol=inst.tradingsymbol,
                instrument_token=pos.instrument_token,
                transaction_type="SELL" if pos.net_qty > 0 else "BUY",
                order_type=order_type,
                qty=abs(pos.net_qty) if qty is None else qty,
                limit_price=limit,
                trigger_price=trigger,
            )
            order_id = store.insert_order_intent(
                conn,
                req=req,
                run_id=self.run_id,
                config_version_id=self.config_version_id,
                position_id=position_id,
                leg=leg,
                exit_seq=seq,
                strategy_version=None,
                now=self._now(),
            )
        await self._place(order_id, req)

    # ================================================================ broker sync

    async def sync(self) -> None:
        """Pull broker orders and trades, record new executions, and maintain positions."""
        async with self._lock:
            await self._sync_unlocked()
            with self.db.begin() as conn:
                ids = store.open_position_ids(conn, self.run_id)
            for pid in ids:
                await self._maintain(pid)

    async def _sync_unlocked(self) -> set[uuid.UUID]:
        broker_orders = await self.broker.orders()
        trades = await self.broker.trades()
        by_tag = {o.tag: o for o in broker_orders}
        touched: set[uuid.UUID] = set()
        now = self._now()
        with self.db.begin() as conn:
            local = store.run_orders(conn, self.run_id)
            by_broker_id: dict[str, store.OrderRow] = {}
            for row in local:
                snap = by_tag.get(row.tag)
                if snap is None:
                    continue
                new = apply_snapshot(row.state, snap)
                if new != row.state:
                    row = store.save_transition(
                        conn,
                        row,
                        new,
                        event_type="BROKER_UPDATE",
                        now=now,
                        broker_payload=_order_payload(snap),
                        prices=(snap.order_type, snap.limit_price, snap.trigger_price),
                    )
                    if row.position_id is not None:
                        touched.add(row.position_id)
                by_broker_id[snap.broker_order_id] = row
            seen = store.recorded_trade_ids(conn, self.run_id)
            for t in trades:
                if t.trade_id in seen:
                    continue
                row_for_trade = by_broker_id.get(t.broker_order_id)
                if row_for_trade is None:
                    continue  # not an AlgoT order of this run: reconciliation flags it (M4c)
                if (
                    store.record_execution(
                        conn,
                        order_id=row_for_trade.id,
                        trade=t,
                        charges=self._charges(t),
                        charge_model_version=self.costs.version,
                        received_at=now,
                    )
                    and row_for_trade.position_id is not None
                ):
                    touched.add(row_for_trade.position_id)
            for pid in touched:
                self._refresh_position(conn, pid, now)
        return touched

    def _charges(self, t: BrokerTrade) -> Decimal:
        value = float(t.price) * t.qty
        return _dec(self.costs.charges(value, buy=t.transaction_type == "BUY"))

    def _refresh_position(self, conn: Any, position_id: uuid.UUID, now: datetime) -> None:
        pos = store.load_position(conn, position_id)
        b = store.position_book(conn, position_id, pos.intended_side)
        orders = store.position_orders(conn, position_id)
        state = _position_state(pos, b.net_qty, b.max_entered_qty, orders)
        if (state, b.net_qty, b.net_pnl) != (
            pos.state,
            pos.net_qty,
            pos.net_pnl,
        ) or state != pos.state:
            store.save_position(conn, pos, b, state, now=now)

    async def _maintain(self, position_id: uuid.UUID) -> None:
        """Bring one position's exit-side order in line with its net quantity, then its state."""
        await self._align_exit_order(position_id)
        with self.db.begin() as conn:
            self._refresh_position(conn, position_id, self._now())
            pos = store.load_position(conn, position_id)
        if pos.state in INCIDENT_STATES:
            self.incidents.open(position_id, pos.state, {"mode": "oms", "db_net_qty": pos.net_qty})

    async def _align_exit_order(self, position_id: uuid.UUID) -> None:
        with self.db.begin() as conn:
            self._refresh_position(conn, position_id, self._now())
            pos = store.load_position(conn, position_id)
            orders = store.position_orders(conn, position_id)
        live_exit = _live_exit(orders)
        sign = 1 if pos.intended_side == "LONG" else -1
        if pos.net_qty == 0:
            if (
                live_exit is not None
                and live_exit.state.pending_action == "NONE"
                and live_exit.state.submission == "ACKED"
            ):
                await self._action(live_exit, "CANCEL")  # nothing left to protect
            return
        if pos.net_qty * sign < 0:
            await self._handle_reversed(position_id, pos)
            return
        if pos.state in EXITING_STATES:
            return  # exits are driven by exit_position
        if live_exit is None:
            prices = self._stop_prices(position_id, orders)
            if prices is not None:
                await self._place_exit_order(
                    position_id,
                    pos,
                    leg="STOP",
                    order_type="SL",
                    limit=prices[1],
                    trigger=prices[0],
                )
            return
        open_qty = live_exit.state.qty - live_exit.state.filled_qty
        if (
            live_exit.leg == "STOP"
            and live_exit.state.submission == "ACKED"
            and live_exit.state.pending_action == "NONE"
            and open_qty != abs(pos.net_qty)
        ):
            assert live_exit.trigger_price is not None  # noqa: S101 - a stop has a trigger
            if live_exit.state.modify_count >= self.oms.modify_soft_cap:
                await self._replace_stop(
                    position_id, live_exit, live_exit.trigger_price, live_exit.limit_price
                )
            else:
                await self._action(
                    live_exit,
                    "MODIFY",
                    ModifyRequest(
                        order_type="SL",
                        limit_price=live_exit.limit_price,
                        trigger_price=live_exit.trigger_price,
                        qty=live_exit.state.filled_qty + abs(pos.net_qty),
                    ),
                )

    async def _handle_reversed(self, position_id: uuid.UUID, pos: store.PositionRow) -> None:
        """Two exits filled: the position is on the wrong side (A-DUAL-EXIT).

        Cancel any wrong-way exit order, then buy back (or sell) the excess, sized from the
        broker's net quantity, at once. Called from every sync, which the session runs every
        second while an exit or an incident is open, so the reversal is seen within 5 s and the
        excess order goes out in the same pass.
        """
        long = pos.intended_side == "LONG"
        inc = self.incidents.open(
            position_id, "REVERSED", {"mode": "oms", "db_net_qty": pos.net_qty}
        )
        with self.db.begin() as conn:
            orders = store.position_orders(conn, position_id)
        wrong_way = _live_exit(orders)
        if (
            wrong_way is not None
            and wrong_way.state.submission == "ACKED"
            and wrong_way.state.pending_action == "NONE"
        ):
            await self._action(wrong_way, "CANCEL")
        try:
            broker_net = (await self.broker.net_positions()).get(pos.instrument_token, 0)
        except (OutcomeUnknown, BrokerUnavailable, BrokerRejected):
            return  # sized from the broker or not at all; the next sync tries again
        need = excess_order(intended_long=long, broker_net=broker_net)
        if need is None:
            return  # the broker does not agree it is reversed: reconciliation settles it
        side, qty = need
        excess = [o for o in orders if o.leg == "EXCESS_FLATTEN"]
        covered = sum(o.state.qty - o.state.filled_qty for o in excess if o.state.live)
        if covered >= qty:
            return
        if len(excess) >= MAX_EXCESS_ATTEMPTS:
            audit(
                self.db,
                "INCIDENT_NEEDS_OPERATOR",
                {
                    "run_id": str(self.run_id),
                    "incident_id": inc.id,
                    "position_id": str(position_id),
                    "broker_net": broker_net,
                },
                self._now,
                severity="CRITICAL",
                body=f"Position {position_id} is still reversed after {len(excess)} excess "
                "flatten orders; manual action needed",
            )
            return
        limit = (
            None
            if self.emergency_limit is None
            else self.emergency_limit(pos.instrument_token, side == "BUY")
        )
        if limit is None:
            self.incidents.record_action(position_id, "NO_PRICE", {"broker_net": broker_net})
            return
        self.incidents.record_action(
            position_id,
            "EXCESS_FLATTEN",
            {"side": side, "qty": qty - covered, "broker_net": broker_net, "limit": str(limit)},
        )
        await self._place_exit_order(
            position_id,
            pos,
            leg="EXCESS_FLATTEN",
            order_type="LIMIT",
            limit=limit,
            trigger=None,
            qty=qty - covered,
        )

    def incident_resolved(self, position_id: uuid.UUID) -> bool:
        """The position is out of the incident states and has no live excess order."""
        with self.db.begin() as conn:
            pos = store.load_position(conn, position_id)
            orders = store.position_orders(conn, position_id)
        return pos.state not in INCIDENT_STATES and not any(
            o.leg == "EXCESS_FLATTEN" and o.state.live for o in orders
        )

    async def _incident_qty(self, pos: store.PositionRow) -> int:
        """Quantity to exit: our net quantity, or the broker's while an incident is open."""
        ours = abs(pos.net_qty)
        if self.incidents.for_position(pos.id) is None:
            return ours
        try:
            net = (await self.broker.net_positions()).get(pos.instrument_token, 0)
        except (OutcomeUnknown, BrokerUnavailable, BrokerRejected):
            return ours
        qty = remainder_qty(intended_long=pos.intended_side == "LONG", broker_net=net)
        if qty != ours:
            self.incidents.record_action(
                pos.id, "SIZED_FROM_BROKER", {"db_qty": ours, "broker_qty": qty}
            )
        return qty

    def _stop_prices(
        self, position_id: uuid.UUID, orders: list[store.OrderRow]
    ) -> tuple[Decimal, Decimal] | None:
        """The latest stop's prices, else the signal's stop and stop-limit."""
        stops = [o for o in orders if o.leg == "STOP" and o.trigger_price is not None]
        if stops:
            last = stops[-1]
            assert last.trigger_price is not None  # noqa: S101 - filtered above
            return last.trigger_price, last.limit_price
        signals = table_of(Signal)
        decisions = table_of(RiskDecision)
        positions = store.POSITIONS
        with self.db.begin() as conn:
            r = conn.execute(
                select(signals.c.stop, signals.c.features)
                .join(decisions, decisions.c.signal_id == signals.c.id)
                .join(positions, positions.c.risk_decision_id == decisions.c.id)
                .where(positions.c.id == position_id)
            ).one_or_none()
        if r is None:
            return None
        stop_limit = r.features.get("stop_limit") if isinstance(r.features, dict) else None
        if stop_limit is None:
            return None
        return Decimal(str(r.stop)), Decimal(str(stop_limit))


def _live_exit(orders: list[store.OrderRow]) -> store.OrderRow | None:
    live = [o for o in orders if o.leg in EXIT_LEGS and o.state.live]
    if len(live) > 1:  # pragma: no cover - the database index forbids it
        raise RuntimeError("more than one live exit-side order")
    return live[0] if live else None


def _position_state(
    pos: store.PositionRow, net: int, max_entered: int, orders: list[store.OrderRow]
) -> str:
    sign = 1 if pos.intended_side == "LONG" else -1
    entry_live = any(o.leg == "ENTRY" and o.state.live for o in orders)
    live_exit = _live_exit(orders)
    if net == 0:
        if entry_live:
            return "ENTERING"
        if live_exit is not None:
            return pos.state if pos.state in EXITING_STATES else "EXITING"
        return "CLOSED" if max_entered > 0 else "FLAT"
    if net * sign < 0:
        return "REVERSED"
    if (
        live_exit is not None
        and live_exit.state.pending_action == "CANCEL"
        and live_exit.state.pending_outcome == "UNKNOWN"
    ):
        return "DUAL_EXIT_RISK"  # the old exit may still be live: no second one until settled
    if pos.state in EXITING_STATES:
        return pos.state
    if live_exit is None:
        return "UNPROTECTED"
    if live_exit.state.submission == "UNKNOWN" or live_exit.state.pending_outcome == "UNKNOWN":
        return "STOP_UNKNOWN"
    if live_exit.order_type == "LIMIT":
        return "EXITING"
    return "PROTECTED"


def _order_payload(o: BrokerOrder) -> dict[str, Any]:
    return {
        "broker_order_id": o.broker_order_id,
        "status": o.status,
        "qty": o.qty,
        "filled_qty": o.filled_qty,
        "order_type": o.order_type,
        "price": str(o.limit_price),
        "trigger_price": None if o.trigger_price is None else str(o.trigger_price),
        "modifications": o.modifications,
        "status_message": o.status_message,
    }


__all__ = ["InstrumentRef", "OrderManager"]
