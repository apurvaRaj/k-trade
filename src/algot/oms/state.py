"""Order state as four fields (ADR-0013), as pure transitions.

``submission`` says whether the broker has the order; ``broker_status`` is the broker's last
word on it; ``filled_qty`` only grows; ``pending_action`` with ``pending_outcome`` tracks an
in-flight modify or cancel. Remaining quantity is derived. The store persists a state and an
``order_events`` row for every transition.

UNKNOWN is live (ADR-0006): it counts toward exposure, is looked up by tag, and an UNKNOWN
entry is never re-submitted.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal

from algot.broker.orders import TERMINAL_STATUSES, BrokerOrder

Submission = Literal["PENDING_SUBMIT", "ACKED", "REJECTED_ON_SUBMIT", "UNKNOWN", "NOT_ACCEPTED"]
PendingAction = Literal["NONE", "MODIFY", "CANCEL"]
PendingOutcome = Literal["PENDING", "DONE", "REJECTED", "UNKNOWN"]
PlaceOutcome = Literal["ACKED", "REJECTED", "UNAVAILABLE", "UNKNOWN"]
ActionOutcome = Literal["DONE", "REJECTED", "UNKNOWN"]


class TransitionError(Exception):
    """A transition that the order's current state does not allow."""


@dataclass(frozen=True, slots=True)
class OrderState:
    qty: int
    submission: Submission = "PENDING_SUBMIT"
    broker_status: str | None = None
    filled_qty: int = 0
    pending_action: PendingAction = "NONE"
    pending_outcome: PendingOutcome | None = None
    broker_order_id: str | None = None
    modify_count: int = 0

    @property
    def terminal(self) -> bool:
        """Nothing more can fill: refused, never sent, or closed at the broker."""
        if self.submission in ("REJECTED_ON_SUBMIT", "NOT_ACCEPTED"):
            return True
        return self.submission == "ACKED" and self.broker_status in TERMINAL_STATUSES

    @property
    def live(self) -> bool:
        """Counts toward exposure: may still fill. PENDING_SUBMIT and UNKNOWN are live."""
        return not self.terminal

    @property
    def remaining(self) -> int:
        return 0 if self.terminal else self.qty - self.filled_qty

    def as_columns(self) -> dict[str, object]:
        return {
            "qty": self.qty,
            "submission": self.submission,
            "broker_status": self.broker_status,
            "filled_qty": self.filled_qty,
            "pending_action": self.pending_action,
            "pending_outcome": self.pending_outcome,
            "broker_order_id": self.broker_order_id,
            "modify_count": self.modify_count,
        }


def on_place(s: OrderState, outcome: PlaceOutcome, broker_order_id: str | None) -> OrderState:
    """Result of the place call for a PENDING_SUBMIT order."""
    if s.submission != "PENDING_SUBMIT":
        raise TransitionError(f"place result for an order in {s.submission}")
    if outcome == "ACKED":
        if broker_order_id is None:
            raise TransitionError("an acknowledged order needs a broker order id")
        return replace(s, submission="ACKED", broker_order_id=broker_order_id)
    if outcome == "REJECTED":
        return replace(s, submission="REJECTED_ON_SUBMIT")
    if outcome == "UNAVAILABLE":
        return replace(s, submission="NOT_ACCEPTED")
    return replace(s, submission="UNKNOWN")


def begin_action(s: OrderState, action: Literal["MODIFY", "CANCEL"]) -> OrderState:
    """Record a modify or cancel before the broker call. A modify counts at once, because an
    unknown outcome may still have used one of the broker's 25 modifications."""
    if s.submission != "ACKED" or s.broker_order_id is None:
        raise TransitionError(f"{action} needs an acknowledged order, not {s.submission}")
    if s.terminal:
        raise TransitionError(f"{action} on a terminal order ({s.broker_status})")
    if s.pending_action != "NONE":
        raise TransitionError(f"{action} while a {s.pending_action} is pending")
    count = s.modify_count + 1 if action == "MODIFY" else s.modify_count
    return replace(s, pending_action=action, pending_outcome="PENDING", modify_count=count)


def end_action(s: OrderState, outcome: ActionOutcome, *, new_qty: int | None = None) -> OrderState:
    """Result of the modify or cancel call. DONE and REJECTED clear the pending action;
    UNKNOWN keeps it until a broker snapshot settles it."""
    if s.pending_action == "NONE":
        raise TransitionError("no pending action to end")
    if outcome == "UNKNOWN":
        return replace(s, pending_outcome="UNKNOWN")
    qty = new_qty if (outcome == "DONE" and new_qty is not None) else s.qty
    status = s.broker_status
    if outcome == "DONE" and s.pending_action == "CANCEL":
        status = "CANCELLED"
    return replace(s, pending_action="NONE", pending_outcome=None, qty=qty, broker_status=status)


def apply_snapshot(s: OrderState, o: BrokerOrder) -> OrderState:
    """Merge the broker's view. Filled quantity never decreases; a snapshot settles an UNKNOWN
    submission or an UNKNOWN or PENDING action outcome."""
    if s.broker_order_id is not None and s.broker_order_id != o.broker_order_id:
        raise TransitionError("snapshot is for another broker order")
    in_flight = s.pending_outcome == "PENDING"  # the call has not returned yet: keep it
    return replace(
        s,
        submission="ACKED",
        broker_order_id=o.broker_order_id,
        broker_status=o.status,
        qty=o.qty,
        filled_qty=max(s.filled_qty, o.filled_qty),
        modify_count=max(s.modify_count, o.modifications),
        pending_action=s.pending_action if in_flight else "NONE",
        pending_outcome=s.pending_outcome if in_flight else None,
    )


__all__ = [
    "ActionOutcome",
    "OrderState",
    "PendingAction",
    "PendingOutcome",
    "PlaceOutcome",
    "Submission",
    "TransitionError",
    "apply_snapshot",
    "begin_action",
    "end_action",
    "on_place",
]
