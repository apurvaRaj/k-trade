"""Broker order interface (M4, ADR-0020).

The OMS talks to a broker only through ``OrderBroker``. M4 ships one implementation,
``algot.broker.paper.PaperBroker``, which simulates an exchange from live or replayed ticks
and never calls a Kite order endpoint. The Kite order adapter is built for M6
(``broker_test`` mode) behind this same interface, so the OMS code path does not change
(ADR-0008).

Errors say what the OMS may conclude about an order:

- ``BrokerRejected``: the broker received the request and refused it. Nothing changed.
- ``BrokerUnavailable``: the request certainly did not reach the broker (for example the
  connection was refused before sending). Nothing changed.
- ``OutcomeUnknown``: the request may or may not have taken effect (timeout, dropped
  response). The OMS must treat the order as live and look it up by tag (ADR-0006).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal, Protocol

TransactionType = Literal["BUY", "SELL"]
OrderType = Literal["LIMIT", "SL"]  # MARKET and SL-M are not representable (ADR-0007)
BrokerStatus = Literal["OPEN", "TRIGGER_PENDING", "COMPLETE", "CANCELLED", "REJECTED"]

TERMINAL_STATUSES: frozenset[str] = frozenset({"COMPLETE", "CANCELLED", "REJECTED"})


class BrokerError(Exception):
    """Base class for broker call failures."""


class BrokerRejected(BrokerError):
    """The broker refused the request; nothing changed."""


class BrokerUnavailable(BrokerError):
    """The request certainly did not reach the broker; nothing changed."""


class OutcomeUnknown(BrokerError):
    """The request may have taken effect. Treat the order as live and look it up by tag."""


@dataclass(frozen=True, slots=True)
class OrderRequest:
    """Everything needed to place one order. Prices are already tick-rounded."""

    tag: str  # deterministic, also the client order id (ADR-0006)
    exchange: str
    tradingsymbol: str
    instrument_token: int
    transaction_type: TransactionType
    order_type: OrderType
    qty: int
    limit_price: Decimal
    trigger_price: Decimal | None = None

    def __post_init__(self) -> None:
        if self.qty <= 0:
            raise ValueError("qty must be positive")
        if self.limit_price <= 0:
            raise ValueError("limit_price must be positive")
        if (self.order_type == "SL") != (self.trigger_price is not None):
            raise ValueError("an SL order needs a trigger price and a LIMIT order must not")


@dataclass(frozen=True, slots=True)
class ModifyRequest:
    """New values for a working order. ``order_type`` lets a stop become a marketable limit."""

    order_type: OrderType
    limit_price: Decimal
    trigger_price: Decimal | None = None
    qty: int | None = None  # None keeps the current quantity

    def __post_init__(self) -> None:
        if (self.order_type == "SL") != (self.trigger_price is not None):
            raise ValueError("an SL order needs a trigger price and a LIMIT order must not")


@dataclass(frozen=True, slots=True)
class BrokerOrder:
    """The broker's view of one order."""

    broker_order_id: str
    tag: str
    instrument_token: int
    transaction_type: TransactionType
    order_type: OrderType
    status: BrokerStatus
    qty: int
    filled_qty: int
    limit_price: Decimal
    trigger_price: Decimal | None
    modifications: int
    updated_at: datetime
    status_message: str | None = None


@dataclass(frozen=True, slots=True)
class BrokerTrade:
    """One execution. ``qty`` is unsigned; the side comes from the order."""

    trade_id: str
    broker_order_id: str
    instrument_token: int
    transaction_type: TransactionType
    qty: int
    price: Decimal
    exchange_ts: datetime


class OrderBroker(Protocol):
    """The calls the OMS makes. Every order call is preceded by the engine's lock gate."""

    async def place(self, req: OrderRequest) -> str:
        """Place an order and return the broker order id."""
        ...

    async def modify(self, broker_order_id: str, req: ModifyRequest) -> None: ...

    async def cancel(self, broker_order_id: str) -> None: ...

    async def orders(self) -> Sequence[BrokerOrder]:
        """Today's orders, newest state of each."""
        ...

    async def trades(self) -> Sequence[BrokerTrade]:
        """Today's executions."""
        ...

    async def net_positions(self) -> dict[int, int]:
        """Signed net quantity per instrument token for today's MIS positions."""
        ...


__all__ = [
    "TERMINAL_STATUSES",
    "BrokerError",
    "BrokerOrder",
    "BrokerRejected",
    "BrokerStatus",
    "BrokerTrade",
    "BrokerUnavailable",
    "ModifyRequest",
    "OrderBroker",
    "OrderRequest",
    "OrderType",
    "OutcomeUnknown",
    "TransactionType",
]
