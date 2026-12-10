"""Charge model v1 and spread/slippage buckets (M0 research spec section 6).

Charges are Zerodha's published equity-intraday schedule, checked 6 to 7 Dec 2026, stored as
version ``zerodha-eq-intraday-2026-12``. A new schedule is a new version; past estimates are
never rewritten.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

CHARGE_MODEL_VERSION = "zerodha-eq-intraday-2026-12"

CRORE = 10_000_000.0


@dataclass(frozen=True, slots=True)
class ChargeSchedule:
    brokerage_rate: float = 0.0003
    brokerage_cap: float = 20.0
    stt_sell_rate: float = 0.00025
    txn_rate: float = 0.0000307
    sebi_per_crore: float = 10.0
    stamp_buy_rate: float = 0.00003
    ipft_per_crore: float = 0.01
    gst_rate: float = 0.18
    auto_square_off_fee: float = 50.0  # per order, plus GST

    def order_charges(self, value: float, *, buy: bool) -> float:
        """All charges for one executed order of ``value`` rupees (both sides of the formula)."""
        if value <= 0:
            return 0.0
        brokerage = min(self.brokerage_rate * value, self.brokerage_cap)
        txn = self.txn_rate * value
        sebi = self.sebi_per_crore * value / CRORE
        ipft = self.ipft_per_crore * value / CRORE
        stt = 0.0 if buy else self.stt_sell_rate * value
        stamp = self.stamp_buy_rate * value if buy else 0.0
        gst = self.gst_rate * (brokerage + txn + sebi)
        return brokerage + txn + sebi + ipft + stt + stamp + gst

    def auto_square_off_charge(self) -> float:
        return self.auto_square_off_fee * (1 + self.gst_rate)


ZERODHA_EQ_INTRADAY_2026_12 = ChargeSchedule()


class Bucket(StrEnum):
    A = "A"
    B = "B"
    C = "C"


@dataclass(frozen=True, slots=True)
class BucketCosts:
    half_spread: float  # fraction of price, mid to touch
    marketable_slippage: float  # touch to fill, marketable orders
    stop_slippage: float  # touch to fill, triggered stops


BUCKETS: dict[Bucket, BucketCosts] = {
    Bucket.A: BucketCosts(0.0002, 0.0002, 0.0005),
    Bucket.B: BucketCosts(0.0004, 0.0004, 0.0010),
    Bucket.C: BucketCosts(0.0007, 0.0007, 0.0020),
}

BUCKET_A_MIN_MDTV = 500 * CRORE
BUCKET_B_MIN_MDTV = 100 * CRORE
BUCKET_C_MIN_MDTV = 25 * CRORE


def bucket_for(mdtv: float) -> Bucket | None:
    """Liquidity bucket from the 20-session median daily traded value; None below the floor."""
    if mdtv >= BUCKET_A_MIN_MDTV:
        return Bucket.A
    if mdtv >= BUCKET_B_MIN_MDTV:
        return Bucket.B
    if mdtv >= BUCKET_C_MIN_MDTV:
        return Bucket.C
    return None


@dataclass(frozen=True, slots=True)
class Scenario:
    """Cost scenario (spec section 6.3). Multipliers apply to simulated fills and charges."""

    name: str
    half_spread_x: float = 1.0
    slippage_x: float = 1.0
    stop_slippage_x: float = 1.0
    short_stop_slippage_x: float = 1.0  # extra, short-side stops only
    charges_x: float = 1.0


BASE = Scenario("base")
STRESS = Scenario("stress", half_spread_x=2.0, slippage_x=1.5, stop_slippage_x=1.5)
SHORT_SQUEEZE = Scenario("short_squeeze", short_stop_slippage_x=2.0)
DOUBLE = Scenario("double", half_spread_x=2.0, slippage_x=2.0, stop_slippage_x=2.0, charges_x=2.0)
SCENARIOS = {s.name: s for s in (BASE, STRESS, SHORT_SQUEEZE, DOUBLE)}


@dataclass(frozen=True, slots=True)
class CostModel:
    """Charges plus bucket costs under one scenario."""

    schedule: ChargeSchedule = ZERODHA_EQ_INTRADAY_2026_12
    scenario: Scenario = BASE
    version: str = CHARGE_MODEL_VERSION

    def half_spread(self, bucket: Bucket, price: float, tick: float) -> float:
        """Half-spread in rupees, never under half a tick."""
        hs = BUCKETS[bucket].half_spread * self.scenario.half_spread_x * price
        return max(hs, tick / 2)

    def marketable_cost(self, bucket: Bucket, price: float, tick: float) -> float:
        """Rupees per share a marketable order pays from mid (half-spread + slippage)."""
        slip = BUCKETS[bucket].marketable_slippage * self.scenario.slippage_x * price
        return self.half_spread(bucket, price, tick) + slip

    def stop_cost(self, bucket: Bucket, price: float, tick: float, *, short: bool) -> float:
        """Rupees per share a triggered stop pays (half-spread + stop slippage)."""
        mult = self.scenario.stop_slippage_x * (
            self.scenario.short_stop_slippage_x if short else 1.0
        )
        slip = BUCKETS[bucket].stop_slippage * mult * price
        return self.half_spread(bucket, price, tick) + slip

    def charges(self, value: float, *, buy: bool) -> float:
        return self.schedule.order_charges(value, buy=buy) * self.scenario.charges_x


def round_trip_estimate_pct(
    bucket: Bucket, price: float, tick: float, notional: float, model: CostModel | None = None
) -> float:
    """Planning estimate of a round trip as a fraction of notional (spec section 2).

    Charges for a buy and a sell of ``notional`` plus entry (marketable) and exit spread and
    slippage. The exit is costed as a triggered stop: the estimate guards a losing trade's R
    (cost floor) and its size, and a loser leaves through the stop. Decisions always use the
    base scenario, as the engine would; stress scenarios change fills, not decisions.
    """
    m = model or CostModel()
    if notional <= 0 or price <= 0:
        raise ValueError("notional and price must be positive")
    charges = m.charges(notional, buy=True) + m.charges(notional, buy=False)
    per_share = m.marketable_cost(bucket, price, tick) + m.stop_cost(
        bucket, price, tick, short=False
    )
    return charges / notional + per_share / price


__all__ = [
    "BASE",
    "BUCKETS",
    "CHARGE_MODEL_VERSION",
    "DOUBLE",
    "SCENARIOS",
    "SHORT_SQUEEZE",
    "STRESS",
    "ZERODHA_EQ_INTRADAY_2026_12",
    "Bucket",
    "BucketCosts",
    "ChargeSchedule",
    "CostModel",
    "Scenario",
    "bucket_for",
    "round_trip_estimate_pct",
]
