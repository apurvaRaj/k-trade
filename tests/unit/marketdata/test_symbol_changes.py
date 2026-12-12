"""NSE symbol-change list: parsing and point-in-time resolution (ADR-0017)."""

from __future__ import annotations

from datetime import date

import pytest

from algot.marketdata import fo_membership as fo
from algot.marketdata.symbol_changes import (
    Change,
    SymbolChangeError,
    SymbolResolver,
    parse_symbol_change_csv,
)

HEADER = (
    "SM_NAME,SM_KEY_SYMBOL,SM_NEW_SYMBOL,SM_APPLICABLE_FROM\n"
    "Zomato Limited,ZOMATO,ETERNAL,09-APR-2025\n"
    "Same Co,SAME,SAME,01-JAN-2020\n"
)


def test_parses_with_and_without_header() -> None:
    assert parse_symbol_change_csv(HEADER) == [
        Change("ZOMATO", "ETERNAL", date(2025, 4, 9), "Zomato Limited")
    ]
    bare = "﻿Old Co Ltd, oldco , NEWCO ,14-Aug-2008\n\n"
    assert parse_symbol_change_csv(bare) == [
        Change("OLDCO", "NEWCO", date(2008, 8, 14), "Old Co Ltd")
    ]
    assert parse_symbol_change_csv("") == []


def test_parses_live_nse_header() -> None:
    # Header of nsearchives symbolchange.csv as served in Dec 2026.
    live = (
        "NAME OF THE COMPANY,OLD SYMBOL,NEW SYMBOL,EFFECTIVE DATE\n"
        "Zomato Limited,ZOMATO,ETERNAL,09-APR-2025\n"
    )
    assert parse_symbol_change_csv(live) == [
        Change("ZOMATO", "ETERNAL", date(2025, 4, 9), "Zomato Limited")
    ]


def test_bad_rows_are_refused() -> None:
    with pytest.raises(SymbolChangeError, match="short row"):
        parse_symbol_change_csv("A,B\n")
    with pytest.raises(SymbolChangeError, match="unrecognised date"):
        parse_symbol_change_csv("Co,A,B,someday\n")


def test_resolution_follows_chains_point_in_time() -> None:
    r = SymbolResolver(
        [
            Change("A", "B", date(2024, 1, 10)),
            Change("B", "C", date(2025, 6, 1)),
            # "A" is later reused by an unrelated company and renamed again.
            Change("A", "Z", date(2026, 3, 1)),
        ]
    )
    assert len(r) == 3
    assert r.current("A", date(2023, 5, 1)) == "C"  # A -> B -> C
    assert r.current("A", date(2024, 1, 10)) == "C"  # seen on the change day: still old A
    assert r.current("B", date(2024, 6, 1)) == "C"
    assert r.current("A", date(2025, 1, 1)) == "Z"  # the second company that used A
    assert r.current("C", date(2025, 7, 1)) == "C"
    assert r.current("UNRELATED", date(2025, 7, 1)) == "UNRELATED"


def test_a_swap_on_one_day_does_not_loop() -> None:
    r = SymbolResolver([Change("A", "B", date(2024, 1, 1)), Change("B", "A", date(2024, 1, 1))])
    assert r.current("A", date(2023, 1, 1)) == "B"


def test_a_rename_stays_one_membership_period() -> None:
    d1, d2, d3 = date(2025, 4, 7), date(2025, 4, 8), date(2025, 4, 9)
    daily = {d1: {"ZOMATO", "INFY"}, d2: {"ZOMATO", "INFY"}, d3: {"ETERNAL", "INFY"}}
    resolver = SymbolResolver([Change("ZOMATO", "ETERNAL", d3)])
    resolved, renamed = fo.resolve_daily(daily, resolver)
    assert renamed == {"ZOMATO": "ETERNAL"}
    assert fo.build_periods(resolved, [d1, d2, d3]) == [
        fo.Period("ETERNAL", d1, d3),
        fo.Period("INFY", d1, d3),
    ]
    unresolved, none = fo.resolve_daily(daily, None)
    assert none == {}
    assert len(fo.build_periods(unresolved, [d1, d2, d3])) == 3  # without the map: split in two
