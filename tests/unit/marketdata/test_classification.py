"""Pure classification rules: completeness categories (P1-07) and live-vs-broker comparison."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from algot.marketdata.bars import BarFlag
from algot.marketdata.completeness import classify_minute as completeness
from algot.marketdata.repair import HistBar, LiveBar, classify_minute, preopen_verdict

M = datetime(2026, 12, 4, 4, 0, tzinfo=UTC)
NT = int(BarFlag.NO_TRADE)


@pytest.mark.req("A-COMPLETENESS")
@pytest.mark.parametrize(
    ("hist", "live", "rejected", "halt", "expected"),
    [
        (0, None, False, False, "complete"),
        (NT, None, False, False, "complete"),
        (int(BarFlag.EXCLUDED), None, False, False, "excluded"),
        (None, None, True, False, "excluded"),
        (0, None, False, True, "halt"),
        (None, None, False, True, "halt"),
        (None, (NT, 0), False, False, "no_trade"),
        (None, (int(BarFlag.NO_TRADE | BarFlag.SYNTHETIC), 0), False, False, "no_trade"),
        (None, (0, 500), False, False, "missing"),
        (None, (int(BarFlag.INCOMPLETE | BarFlag.UNATTRIBUTED), 80), False, False, "missing"),
        (None, None, False, False, "unresolved"),
        # A live bar flagged incomplete with no volume is not evidence of no trade.
        (None, (int(BarFlag.INCOMPLETE), 0), False, False, "unresolved"),
    ],
)
def test_completeness_categories(
    hist: int | None, live: tuple[int, int] | None, rejected: bool, halt: bool, expected: str
) -> None:
    assert completeness(M, hist, live, rejected, halt) == expected


def _live(volume: int = 100, flags: int = 0, close: str = "10") -> LiveBar:
    return LiveBar(Decimal(10), Decimal(11), Decimal(9), Decimal(close), volume, flags)


HIST = HistBar(Decimal(10), Decimal(11), Decimal(9), Decimal(10), 100)


@pytest.mark.parametrize(
    ("live", "hist", "expected"),
    [
        (None, None, None),
        (None, HIST, "hist_only"),
        (_live(0, NT), None, "both_no_trade"),
        (_live(10, int(BarFlag.INCOMPLETE)), None, "live_unusable"),
        (_live(10), None, "live_traded_hist_missing"),
        (_live(flags=int(BarFlag.LATE_TICK)), HIST, "live_unusable"),
        (_live(close="10.5"), HIST, "price_diff"),
        (_live(106), HIST, "volume_diff"),
        (_live(104), HIST, "match"),
    ],
)
def test_live_vs_broker_categories(
    live: LiveBar | None, hist: HistBar | None, expected: str | None
) -> None:
    assert classify_minute(live, hist, Decimal(5)) == expected


@pytest.mark.req("FR-03")
def test_preopen_convention_verdict() -> None:
    excl = [(1_000, 50_000, 1_010)] * 5
    incl = [(1_000, 50_000, 51_000)] * 5
    assert preopen_verdict(excl, Decimal(5))["verdict"] == "excludes_preopen"
    assert preopen_verdict(incl, Decimal(5))["verdict"] == "includes_preopen"
    assert preopen_verdict(excl + incl, Decimal(5))["verdict"] == "inconclusive"
    assert preopen_verdict(excl[:2], Decimal(5))["verdict"] == "inconclusive"  # too few
    assert preopen_verdict([(0, 0, 0)] * 5, Decimal(5))["votes"] == {"inconclusive": 5}
