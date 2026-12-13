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
- Exchange rules, the same as live (oms.md D3, D4): an order priced outside the day's price
  band is rejected, and no order fills while the last price sits on a band limit (a locked
  circuit, as SimBroker's ``locked``). An order that would raise the position's notional
  beyond the 1x capital is rejected like Kite's "Insufficient funds"; orders that reduce a
  position need no margin. Rejections go through the OMS reject path and are recorded there
  (``PLACE_REJECTED`` event with the message).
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
        bands: Mapping[int, tuple[Decimal, Decimal]] | None = None,
        margin_capital: Decimal | None = None,
    ) -> None:
        self._ticks = dict(tick_sizes)
        self._now = now
        self._slip = slippage_ticks
        self._cap = float(volume_cap_pct) / 100
        self._bands = dict(bands) if bands is not None else {}
        self._margin = margin_capital  # capital x leverage (1x); None: no margin check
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
        self._check_band(req.instrument_token, req.limit_price, req.trigger_price)
        self._check_margin(req)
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
        self._check_band(o.instrument_token, req.limit_price, req.trigger_price)
        self._check_margin(
            OrderRequest(
                tag=o.tag,
                exchange="NSE",
                tradingsymbol="",
                instrument_token=o.instrument_token,
                transaction_type=o.transaction_type,
                order_type=req.order_type,
                qty=qty - o.filled_qty,
                limit_price=req.limit_price,
                trigger_price=req.trigger_price,
            ),
            exclude=broker_order_id,
        )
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

    def _check_band(self, token: int, limit_price: Decimal, trigger_price: Decimal | None) -> None:
        band = self._bands.get(token)
        if band is None:
            return
        low, high = band
        for price in (limit_price, trigger_price):
            if price is not None and not low <= price <= high:
                raise BrokerRejected(f"price {price} is outside the circuit limits {low} to {high}")

    def _net_and_cost(self) -> dict[int, tuple[int, Decimal]]:
        """Net quantity and open notional per instrument, from trades (average entry price)."""
        qty: dict[int, int] = {}
        side_qty: dict[tuple[int, str], int] = {}
        side_cost: dict[tuple[int, str], Decimal] = {}
        for t in self._trades:
            sign = t.qty if t.transaction_type == "BUY" else -t.qty
            qty[t.instrument_token] = qty.get(t.instrument_token, 0) + sign
            k = (t.instrument_token, t.transaction_type)
            side_qty[k] = side_qty.get(k, 0) + t.qty
            side_cost[k] = side_cost.get(k, Decimal(0)) + t.price * t.qty
        out: dict[int, tuple[int, Decimal]] = {}
        for tok, net in qty.items():
            k = (tok, "BUY" if net > 0 else "SELL")
            avg = side_cost[k] / side_qty[k] if net != 0 else Decimal(0)
            out[tok] = (net, avg * abs(net))
        return out

    def _check_margin(self, req: OrderRequest, *, exclude: str | None = None) -> None:
        """1x margin: the open notional plus working entries plus this order must fit."""
        if self._margin is None:
            return
        net = self._net_and_cost()
        used = sum((n for _, n in net.values()), Decimal(0))
        for oid, w in self._orders.items():
            o = w.order
            if oid == exclude or o.status in TERMINAL_STATUSES:
                continue
            used += (
                self._increase(net, o.instrument_token, o.transaction_type, o.qty - o.filled_qty)
                * o.limit_price
            )
        need = (
            self._increase(net, req.instrument_token, req.transaction_type, req.qty)
            * req.limit_price
        )
        if need > 0 and used + need > self._margin:
            raise BrokerRejected(
                f"Insufficient funds. Required margin is {need:.2f} but available margin is "
                f"{max(self._margin - used, Decimal(0)):.2f}"
            )

    @staticmethod
    def _increase(net: Mapping[int, tuple[int, Decimal]], token: int, side: str, qty: int) -> int:
        """Shares by which an order would raise the position's absolute size."""
        cur = net.get(token, (0, Decimal(0)))[0]
        new = cur + (qty if side == "BUY" else -qty)
        return max(0, abs(new) - abs(cur))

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
        band = self._bands.get(o.instrument_token)
        if band is not None:
            half = self._ticks[o.instrument_token] / 2
            if ltp >= band[1] - half or ltp <= band[0] + half:
                return None  # locked at a circuit limit: no fills (spec 8.2)
        tick_size = self._ticks[o.instrument_token]
        slip = tick_size * self._slip
        if buy:
            price = tick.best_ask if tick.best_ask is not None else ltp + slip
            price = _round(price, tick_size, up=True)
            if price > o.limit_price or (band is not None and price > band[1]):
                return None
        else:
            price = tick.best_bid if tick.best_bid is not None else ltp - slip
            price = _round(price, tick_size, up=False)
            if price < o.limit_price or price <= 0 or (band is not None and price < band[0]):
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
