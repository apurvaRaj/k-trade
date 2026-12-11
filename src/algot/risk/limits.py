"""Daily pre-trade limits and breakers (M0 spec section 7, architecture pre-trade checks).

Pure state: the caller reports what happened (orders placed, trades closed, mark-to-market),
and asks whether a new entry may be placed. The backtester uses it now; the M4 engine will
feed it from the database instead.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class DailyLimits:
    max_open_positions: int = 3
    daily_loss_cap: float = 1_500.0
    max_consecutive_losses: int = 3
    max_orders_per_day: int = 40
    gross_exposure_cap: float = 100_000.0


@dataclass(slots=True)
class DayRiskState:
    limits: DailyLimits
    slots_used: int = 0  # open positions plus working entry orders (order row = reservation)
    gross_exposure: float = 0.0  # notional of open positions and working entries
    orders_placed: int = 0
    consecutive_losses: int = 0
    realised: float = 0.0  # net of charges paid
    open_mtm: float = 0.0  # unrealised P&L of open positions at the last close
    est_exit_costs: float = 0.0  # estimated cost to close open positions
    halted: set[str] = field(default_factory=set)

    def day_pnl(self) -> float:
        return self.realised + self.open_mtm - self.est_exit_costs

    def refresh_breakers(self) -> None:
        if self.day_pnl() <= -self.limits.daily_loss_cap:
            self.halted.add("daily_loss_cap")
        if self.consecutive_losses >= self.limits.max_consecutive_losses:
            self.halted.add("consecutive_losses")

    def entry_block_reason(self, notional: float) -> str | None:
        """Why a new entry of ``notional`` may not be placed now, or None."""
        self.refresh_breakers()
        if self.halted:
            return sorted(self.halted)[0]
        if self.slots_used >= self.limits.max_open_positions:
            return "max_positions"
        if self.orders_placed >= self.limits.max_orders_per_day:
            return "max_orders"
        if self.gross_exposure + notional > self.limits.gross_exposure_cap + 1e-9:
            return "gross_exposure"
        return None

    def on_trade_closed(self, net_pnl: float) -> None:
        self.consecutive_losses = self.consecutive_losses + 1 if net_pnl < 0 else 0
        self.refresh_breakers()


__all__ = ["DailyLimits", "DayRiskState"]
