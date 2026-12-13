"""Pre-trade risk at runtime (FR-06, FR-07, FR-17, NFR-02, A-UNKNOWN-LIVE, A-HARD-CEILINGS).

Pure: the OMS store measures exposure from the database (working and UNKNOWN orders
included), the engine passes the breaker and data state, and this module decides. Every
check is recorded in ``risk_decisions.checks`` so a rejection can be explained later.

Hard ceilings are re-checked here even though the config loader already refuses values
above them: a limits object built some other way cannot raise them.
"""

from __future__ import annotations

from collections.abc import Set
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from algot.settings import (
    HARD_MAX_LEVERAGE,
    HARD_MAX_OPEN_POSITIONS,
    HARD_MAX_ORDER_NOTIONAL_INR,
    HARD_VENTURE_STOP_INR,
    AppConfig,
)


@dataclass(frozen=True, slots=True)
class RuntimeLimits:
    capital: Decimal
    leverage: Decimal
    venture_stop: Decimal
    max_open_positions: int
    max_order_notional: Decimal
    # Spec 4.5: capital / max positions (Rs 33,000 at 3). Sizing applies it at the reference
    # price; pre-trade does not repeat it at the limit price, which the 0.1% chase lifts.
    position_notional_cap: Decimal
    daily_loss_cap: Decimal
    max_orders_per_day: int
    max_consecutive_losses: int

    @classmethod
    def from_config(cls, cfg: AppConfig) -> RuntimeLimits:
        positions = cfg.risk.max_open_positions
        return cls(
            capital=cfg.capital.capital_inr,
            leverage=cfg.capital.leverage,
            venture_stop=cfg.capital.venture_stop_inr,
            max_open_positions=positions,
            max_order_notional=cfg.risk.max_order_notional_inr,
            position_notional_cap=(cfg.capital.capital_inr / positions).quantize(Decimal(1)),
            daily_loss_cap=cfg.risk.daily_loss_cap_inr,
            max_orders_per_day=cfg.risk.max_orders_per_day,
            max_consecutive_losses=cfg.risk.max_consecutive_losses,
        )

    def clamped(self) -> RuntimeLimits:
        """The same limits, never above the code ceilings."""
        return RuntimeLimits(
            capital=self.capital,
            leverage=min(self.leverage, HARD_MAX_LEVERAGE),
            venture_stop=min(self.venture_stop, HARD_VENTURE_STOP_INR),
            max_open_positions=min(self.max_open_positions, HARD_MAX_OPEN_POSITIONS),
            max_order_notional=min(self.max_order_notional, HARD_MAX_ORDER_NOTIONAL_INR),
            position_notional_cap=self.position_notional_cap,
            daily_loss_cap=self.daily_loss_cap,
            max_orders_per_day=self.max_orders_per_day,
            max_consecutive_losses=self.max_consecutive_losses,
        )


@dataclass(frozen=True, slots=True)
class Exposure:
    """Measured from the database. Working and UNKNOWN orders count as live (ADR-0006)."""

    open_positions: int  # positions holding shares or with a live entry order
    gross_notional: Decimal  # held shares at entry price + live entry remainder at limit
    orders_today: int  # every order row today, rejected ones included
    unknown_orders: int  # orders whose submission or last action outcome is UNKNOWN
    realised_today: Decimal  # net of charges
    unrealised: Decimal = Decimal(0)
    consecutive_losses: int = 0


@dataclass(frozen=True, slots=True)
class EngineFlags:
    """State the engine owns: breakers, stale data, account cleanliness, the venture latch."""

    venture_latched: bool = False
    breakers: Set[str] = field(default_factory=frozenset)
    data_stale: bool = False
    foreign_positions: bool = False  # non-AlgoT positions in the account (A-ACCOUNT)
    unreconciled: bool = False
    incident_open: bool = False  # REVERSED, STOP_UNKNOWN or DUAL_EXIT_RISK not yet closed


@dataclass(frozen=True, slots=True)
class PreTradeDecision:
    approved: bool
    qty: int
    reason: str | None
    checks: dict[str, Any]


def pretrade_check(
    *,
    qty: int,
    limit_price: Decimal,
    limits: RuntimeLimits,
    exposure: Exposure,
    flags: EngineFlags,
) -> PreTradeDecision:
    """Approve an entry of ``qty`` at ``limit_price`` or say why not. First failure wins."""
    lim = limits.clamped()
    notional = limit_price * qty
    gross_cap = lim.capital * lim.leverage
    day_pnl = exposure.realised_today + exposure.unrealised
    checks: dict[str, Any] = {
        "qty": qty,
        "notional": str(notional),
        "gross_after": str(exposure.gross_notional + notional),
        "gross_cap": str(gross_cap),
        "open_positions": exposure.open_positions,
        "orders_today": exposure.orders_today,
        "unknown_orders": exposure.unknown_orders,
        "day_pnl": str(day_pnl),
        "consecutive_losses": exposure.consecutive_losses,
        "breakers": sorted(flags.breakers),
    }
    failures: list[tuple[bool, str]] = [
        (flags.venture_latched, "venture_stop"),
        (exposure.unknown_orders > 0, "unknown_order"),
        (flags.incident_open, "incident_open"),
        (flags.unreconciled, "unreconciled"),
        (flags.foreign_positions, "foreign_positions"),
        (flags.data_stale, "data_stale"),
        (bool(flags.breakers), "breaker"),
        (day_pnl <= -lim.daily_loss_cap, "daily_loss_cap"),
        (exposure.consecutive_losses >= lim.max_consecutive_losses, "consecutive_losses"),
        (qty <= 0, "qty_zero"),
        (exposure.open_positions >= lim.max_open_positions, "max_positions"),
        (exposure.orders_today >= lim.max_orders_per_day, "max_orders"),
        (notional > lim.max_order_notional, "order_notional"),
        (exposure.gross_notional + notional > gross_cap, "gross_exposure"),
    ]
    for failed, reason in failures:
        if failed:
            checks["failed"] = reason
            return PreTradeDecision(False, 0, reason, checks)
    return PreTradeDecision(True, qty, None, checks)


def venture_loss(*, net_pnl_total: Decimal, running_costs: Decimal) -> Decimal:
    """Loss counted against the venture stop: trading losses plus running costs (rule 4)."""
    return running_costs - net_pnl_total


def venture_stop_breached(loss: Decimal, limits: RuntimeLimits) -> bool:
    return loss >= limits.clamped().venture_stop


__all__ = [
    "EngineFlags",
    "Exposure",
    "PreTradeDecision",
    "RuntimeLimits",
    "pretrade_check",
    "venture_loss",
    "venture_stop_breached",
]
