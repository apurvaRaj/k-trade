"""Paper broker: a pessimistic exchange simulator fed by live or replayed ticks (ADR-0021).

It implements ``OrderBroker`` without any network call. There is no code path from here to a
Kite order endpoint, so paper trading cannot place a real order.

Fill rules (pessimistic, in the spirit of the M3 SimBroker, spec section 8.2):

- An order never fills on the tick that was current when it was placed: it waits for the
  next tick (latency).
- A tick fills only against volume traded on that tick: each order accrues
  ``volume_cap_pct`` of the traded volume and fills at most that much, so large orders fill
  partially across ticks.
- A buy fills at the best ask if the tick has one, else at last price plus
  ``slippage_ticks``; it fills only if that price is at or under its limit. Sells mirror it.
- An SL order triggers when the last price reaches its trigger (sell stops at or below,
  buy stops at or above), then works as a limit order at its limit price.
- More than 25 modifications of one order are refused, as Kite does (ADR-0022).
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from algot.broker.marketdata import FeedTick, FeedTicks
from algot.broker.orders import (
    TERMINAL_STATUSES,
    BrokerOrder,
    BrokerRejected,
    BrokerTrade,
    ModifyRequest,
    OrderRequest,
)

BROKER_MAX_MODIFICATIONS = 25


@dataclass(slots=True)
class _Working:
    order: BrokerOrder
    triggered: bool
    capacity: float  # shares this order may still take from traded volume
    seen_tick: int  # tick sequence number when last placed or modified


def _round(price: Decimal, tick: Decimal, *, up: bool) -> Decimal:
    steps = (price / tick).to_integral_value(rounding=ROUND_CEILING if up else ROUND_FLOOR)
    return steps * tick


class PaperBroker:
    def __init__(
        self,
        *,
        tick_sizes: Mapping[int, Decimal],
        now: Callable[[], datetime],
        slippage_ticks: int = 1,
        volume_cap_pct: Decimal = Decimal("10"),
    ) -> None:
        self._ticks = dict(tick_sizes)
        self._now = now
        self._slip = slippage_ticks
        self._cap = float(volume_cap_pct) / 100
        self._orders: dict[str, _Working] = {}
        self._trades: list[BrokerTrade] = []
        self._last_volume: dict[int, int] = {}
        self._tick_seq = 0
        self._order_seq = 0
        self._trade_seq = 0
        # Broker ids are unique in the database across days and restarts.
        self._session = uuid.uuid4().hex[:8].upper()

    # ------------------------------------------------------------------ order calls

    async def place(self, req: OrderRequest) -> str:
        if req.instrument_token not in self._ticks:
            raise BrokerRejected(f"unknown instrument {req.instrument_token}")
        if any(w.order.tag == req.tag for w in self._orders.values()):
            raise BrokerRejected(f"tag {req.tag} already used today")
        self._order_seq += 1
        oid = f"P{self._session}{self._order_seq:08d}"
        self._orders[oid] = _Working(
            order=BrokerOrder(
                broker_order_id=oid,
                tag=req.tag,
                instrument_token=req.instrument_token,
                transaction_type=req.transaction_type,
                order_type=req.order_type,
                status="TRIGGER_PENDING" if req.order_type == "SL" else "OPEN",
                qty=req.qty,
                filled_qty=0,
                limit_price=req.limit_price,
                trigger_price=req.trigger_price,
                modifications=0,
                updated_at=self._now(),
            ),
            triggered=req.order_type == "LIMIT",
            capacity=0.0,
            seen_tick=self._tick_seq,
        )
        return oid

    async def modify(self, broker_order_id: str, req: ModifyRequest) -> None:
        w = self._working(broker_order_id)
        o = w.order
        if o.modifications >= BROKER_MAX_MODIFICATIONS:
            raise BrokerRejected("maximum allowed order modifications exceeded")
        qty = o.qty if req.qty is None else req.qty
        if qty <= o.filled_qty:
            raise BrokerRejected("quantity must exceed the filled quantity")
        triggered = req.order_type == "LIMIT" or (w.triggered and o.order_type == "SL")
        w.order = replace(
            o,
            order_type=req.order_type,
            limit_price=req.limit_price,
            trigger_price=req.trigger_price,
            qty=qty,
            status="OPEN" if triggered else "TRIGGER_PENDING",
            modifications=o.modifications + 1,
            updated_at=self._now(),
        )
        w.triggered = triggered
        w.seen_tick = self._tick_seq

    async def cancel(self, broker_order_id: str) -> None:
        w = self._working(broker_order_id)
        w.order = replace(w.order, status="CANCELLED", updated_at=self._now())

    async def orders(self) -> Sequence[BrokerOrder]:
        return [w.order for w in self._orders.values()]

    async def trades(self) -> Sequence[BrokerTrade]:
        return list(self._trades)

    async def net_positions(self) -> dict[int, int]:
        net: dict[int, int] = {}
        for t in self._trades:
            signed = t.qty if t.transaction_type == "BUY" else -t.qty
            net[t.instrument_token] = net.get(t.instrument_token, 0) + signed
        return {k: v for k, v in net.items() if v != 0}

    def _working(self, broker_order_id: str) -> _Working:
        w = self._orders.get(broker_order_id)
        if w is None:
            raise BrokerRejected(f"unknown order {broker_order_id}")
        if w.order.status in TERMINAL_STATUSES:
            raise BrokerRejected(f"order {broker_order_id} is {w.order.status}")
        return w

    # ------------------------------------------------------------------ restart

    def restore(self, orders: Sequence[BrokerOrder], trades: Sequence[BrokerTrade]) -> None:
        """Seed the simulated exchange with the day's orders and trades after a restart.

        The paper exchange lives in the engine process, so a restart loses it. The database
        holds every acknowledged order and every execution; this rebuilds the book from them
        so start-up reconciliation compares like with like. Working orders wait for the next
        tick, as after a placement.
        """
        if self._orders or self._trades:
            raise RuntimeError("restore only into an empty paper broker")
        for o in orders:
            if o.instrument_token not in self._ticks:
                raise ValueError(f"no tick size for restored order {o.broker_order_id}")
            self._orders[o.broker_order_id] = _Working(
                order=o,
                triggered=o.order_type == "LIMIT" or o.status == "OPEN",
                capacity=0.0,
                seen_tick=self._tick_seq,
            )
        self._trades.extend(trades)

    # ------------------------------------------------------------------ market

    def on_ticks(self, batch: FeedTicks) -> list[BrokerTrade]:
        """Match working orders against one batch of ticks. Returns the new trades."""
        new: list[BrokerTrade] = []
        for tick in batch.ticks:
            self._tick_seq += 1
            traded = self._traded_volume(tick)
            for w in list(self._orders.values()):
                if w.order.instrument_token != tick.instrument_token:
                    continue
                trade = self._match(w, tick, traded, batch.received_at)
                if trade is not None:
                    new.append(trade)
        self._trades.extend(new)
        return new

    def _traded_volume(self, tick: FeedTick) -> int:
        prev = self._last_volume.get(tick.instrument_token)
        self._last_volume[tick.instrument_token] = tick.cumulative_volume
        if prev is None or tick.cumulative_volume < prev:
            return 0  # first tick of the day, or a cumulative-volume reset
        return tick.cumulative_volume - prev

    def _match(
        self, w: _Working, tick: FeedTick, traded: int, received_at: datetime
    ) -> BrokerTrade | None:
        o = w.order
        if o.status in TERMINAL_STATUSES or w.seen_tick >= self._tick_seq:
            return None
        buy = o.transaction_type == "BUY"
        ltp = tick.last_price
        if not w.triggered:
            assert o.trigger_price is not None  # noqa: S101 - SL orders always carry one
            if (buy and ltp >= o.trigger_price) or (not buy and ltp <= o.trigger_price):
                w.triggered = True
                w.order = o = replace(o, status="OPEN", updated_at=received_at)
            else:
                return None
        w.capacity += traded * self._cap
        tick_size = self._ticks[o.instrument_token]
        slip = tick_size * self._slip
        if buy:
            price = tick.best_ask if tick.best_ask is not None else ltp + slip
            price = _round(price, tick_size, up=True)
            if price > o.limit_price:
                return None
        else:
            price = tick.best_bid if tick.best_bid is not None else ltp - slip
            price = _round(price, tick_size, up=False)
            if price < o.limit_price or price <= 0:
                return None
        qty = min(o.qty - o.filled_qty, math.floor(w.capacity))
        if qty <= 0:
            return None
        w.capacity -= qty
        filled = o.filled_qty + qty
        w.order = replace(
            o,
            filled_qty=filled,
            status="COMPLETE" if filled == o.qty else "OPEN",
            updated_at=received_at,
        )
        self._trade_seq += 1
        return BrokerTrade(
            trade_id=f"T{self._session}{self._trade_seq:08d}",
            broker_order_id=o.broker_order_id,
            instrument_token=o.instrument_token,
            transaction_type=o.transaction_type,
            qty=qty,
            price=price,
            exchange_ts=tick.exchange_ts or received_at,
        )


__all__ = ["BROKER_MAX_MODIFICATIONS", "PaperBroker"]
