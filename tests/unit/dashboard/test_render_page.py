"""The redesigned page: read only, no external assets, every section, and the chart helpers."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, time
from decimal import Decimal

from algot.clock import IST
from algot.dashboard import charts, export, health, render

DAY = date(2026, 12, 15)
NOW = datetime(2026, 12, 15, 14, 2, 10, tzinfo=IST)


def _t(h: int, m: int) -> datetime:
    return datetime.combine(DAY, time(h, m), tzinfo=IST)


def _bar(h: int, m: int, o: float, c: float) -> dict:
    return {
        "ts": _t(h, m),
        "open": Decimal(str(o)),
        "high": Decimal(str(max(o, c) + 0.5)),
        "low": Decimal(str(min(o, c) - 0.5)),
        "close": Decimal(str(c)),
        "volume": 1000,
    }


def _charts_section() -> dict:
    return {
        "symbols": [
            {
                "symbol": "TCS<b>",
                "bars": [_bar(9, 16, 100, 101), _bar(9, 17, 101, 100)],
                "fills": [],
                "positions": [
                    {
                        "side": "LONG",
                        "state": "CLOSED",
                        "closed_at": _t(9, 40),
                        "net_qty": 0,
                        "avg_entry": Decimal("100"),
                        "net_pnl": Decimal("-12"),
                    }
                ],
                "working": [],
            },
            {
                "symbol": "INFY",
                "bars": [_bar(10, 2, 1900, 1898), _bar(10, 3, 1898, 1895), _bar(10, 4, 1895, 1896)],
                "fills": [
                    {"ts": _t(10, 2), "price": Decimal("1900"), "signed_qty": -50, "leg": "ENTRY"},
                    {"ts": _t(10, 4), "price": Decimal("1896"), "signed_qty": 10, "leg": "STOP"},
                ],
                "positions": [
                    {
                        "side": "SHORT",
                        "state": "PROTECTED",
                        "closed_at": None,
                        "net_qty": -40,
                        "avg_entry": Decimal("1900"),
                        "net_pnl": None,
                    }
                ],
                "working": [{"leg": "STOP", "limit_price": Decimal("1910")}],
            },
        ],
        "truncated": True,
    }


def _sections() -> dict[str, dict]:
    ledger = [
        {"trade_date": DAY, "run_mode": "paper", "trades": 3, "net_pnl_est": Decimal("716.30")},
        {
            "trade_date": date(2026, 12, 14),
            "run_mode": "paper",
            "trades": 2,
            "net_pnl_est": Decimal("-120.5"),
        },
    ]
    return {
        "status": {
            "calendar": [
                {
                    "session_type": "NORMAL",
                    "open_time": time(9, 15),
                    "close_time": time(15, 30),
                    "note": None,
                }
            ],
            "runs": [
                {
                    "mode": "paper",
                    "status": "RUNNING",
                    "started_at": _t(8, 31),
                    "ended_at": None,
                    "notes": None,
                }
            ],
            "session_events": [{"type": "SESSION_START", "occurred_at": _t(9, 15)}],
        },
        "kite_login": {
            "state": "valid",
            "occurred_at": _t(8, 38),
            "source": "token-file",
            "expires_at": "2026-12-16T06:00:00+05:30",
        },
        "pnl": {
            "ledger": ledger,
            "net_total": Decimal("595.80"),
            "running_costs": Decimal("5020.00"),
            "venture_stop": Decimal("25000"),
            "venture_used": Decimal("4424.20"),
            "venture_headroom": Decimal("20575.80"),
        },
        "universe": {
            "latest": {
                "occurred_at": _t(9, 0),
                "mode": "paper",
                "members": 182,
                "excluded": 98,
                "reasons": {"fo_ban": 4, "low_atr": 17},
            },
            "members": [{"symbol": "INFY", "bucket": "A"}],
        },
        "positions_orders": {
            "positions": [
                {
                    "symbol": "INFY",
                    "side": "SHORT",
                    "state": "OPEN",
                    "net_qty": 50,
                    "net_pnl": Decimal("10.5"),
                    "opened_at": _t(10, 2),
                    "closed_at": None,
                }
            ],
            "orders": [
                {
                    "created_at": _t(10, 2),
                    "symbol": "INFY",
                    "leg": "ENTRY",
                    "side": "SELL",
                    "qty": 50,
                    "filled_qty": 25,
                    "limit_price": Decimal("1904.15"),
                }
            ],
        },
        "stock_charts": _charts_section(),
        "incidents": {
            "alerts": [{"severity": "WARN", "status": "PENDING", "n": 1}],
            "reconciliations": [
                {"trigger": "SCHEDULED", "outcome": "MATCH", "started_at": _t(13, 0)}
            ],
            "events": [
                {"occurred_at": _t(13, 41), "type": "THIN_MINUTE", "payload": '{"minute": "13:40"}'}
            ],
        },
        "data_health": {
            "candles": [
                {"source": "live_feed", "bars": 51234, "symbols": 182, "last_bar": _t(14, 1)}
            ],
            "compliance_coverage": [
                {"dataset": "fo_ban", "part": "daily", "covered_to": date(2026, 12, 12)}
            ],
        },
        "disk": {"volumes": [{"path": "/", "free_gb": 38.4, "used_pct": 36.0, "total_gb": 60.0}]},
    }


def test_page_is_read_only_and_self_contained() -> None:
    html = render.page(DAY, NOW, _sections())
    assert "<form" not in html.lower()
    assert not re.search(r"""(src|href)\s*=\s*["']?\s*(https?:)?//""", html, re.I)
    assert "@import" not in html
    assert "url(http" not in html
    for banned in ("fetch(", "XMLHttpRequest", "WebSocket", "eval(", "innerHTML", "method="):
        assert banned not in html
    assert "Read only. Generated 15 Dec 14:02:10 IST." in html
    assert 'href="/?day=2026-12-14"' in html
    assert 'href="/?day=2026-12-16"' in html


def test_every_section_and_value_is_rendered() -> None:
    html = render.page(DAY, NOW, _sections())
    for name in render.ORDER:
        assert f'id="{name}"' in html
    for text in (
        "20,575.80",
        "4,424.20",
        "5,020.00",
        "25,000.00",
        "1,904.15",
        "51234",
        "fo_ban",
        "token-file",
        "SESSION_START",
        "38.4",
    ):
        assert text in html, text
    assert 'title="covered_to"' in html  # the compliance table and its columns stay


def test_static_page_has_no_server_links_or_refresh() -> None:
    html = render.page(DAY, NOW, _sections(), static=True)
    assert "/?day=" not in html
    assert 'data-static="1"' in html
    assert "Static snapshot: shows the database as it was when generated." in html


def test_all_sections_erroring_still_renders() -> None:
    sections = {name: {"error": "OperationalError"} for name in render.ORDER}
    html = render.page(DAY, NOW, sections)
    assert html.count("unavailable (OperationalError)") >= len(render.ORDER)
    assert f"{len(render.ORDER)} problems" in html
    html = render.page(DAY, NOW, {})  # sections missing entirely
    assert "unavailable (missing)" in html


def test_health_checks_flag_problems_and_link_to_sections() -> None:
    items = health.checks(_sections(), DAY, NOW)
    by_name = {c.name: c for c in items}
    assert by_name["Bar coverage"].tone == "warn"
    assert by_name["Compliance data"].tone == "warn"  # three days behind
    assert by_name["Engine"].tone == "good"
    assert by_name["Venture stop"].text == "17.7% used"
    assert health.verdict(items) == ("warn", "3 to watch")
    assert health.verdict([]) == ("good", "All checks clear")


def test_pnl_bars_sum_by_day_with_text_equivalents() -> None:
    out = charts.pnl_bars(_sections()["pnl"]["ledger"], DAY)
    assert "Tue 15 Dec (this day): net +716.30" in out
    assert "Mon 14 Dec: net -120.50" in out
    assert "Sum of the 2 days shown" in out
    assert "+595.80" in out
    assert charts.pnl_bars([], DAY).startswith('<p class="empty">')


def test_runway_and_split_and_fill_compute_shares() -> None:
    out = charts.runway({"venture_used": Decimal("5000"), "venture_stop": Decimal("25000")})
    assert 'style="width:20.00%"' in out
    assert "20.0% used" in out
    assert "Venture stop usage unknown" in charts.runway({})
    assert 'aria-label="182 members, 98 excluded of 280"' in charts.split(182, "98")
    assert charts.split(None, 1) == ""
    assert 'style="width:50%"' in charts.fill({"qty": 50, "filled_qty": 25})


def test_timeline_marks_are_described_in_text() -> None:
    out = charts.timeline(_sections(), DAY, NOW)
    assert "INFY SHORT OPEN: 10:02:00 to now, net P&amp;L 10.50" in out
    assert "ENTRY SELL INFY 25/50 @ 1,904.15" in out
    assert "THIN_MINUTE 13:41:00" in out
    assert "now 14:02" in out
    # a broken section must not break the timeline
    broken = {
        "status": {"error": "X"},
        "positions_orders": {"error": "X"},
        "incidents": {"error": "X"},
    }
    assert "no positions" in charts.timeline(broken, DAY, datetime(2026, 12, 15, tzinfo=UTC))


def test_export_index_page_links_days_and_is_static() -> None:
    html = export.index_page([DAY, date(2026, 12, 14)], NOW)
    assert 'href="2026-12-15.html"' in html
    assert 'href="2026-12-14.html"' in html
    assert "<script" not in html
    assert "/?day=" not in html
    assert "Read only. Generated 15 Dec 2026 14:02:10 IST." in html


def test_stock_chart_draws_candles_fills_vwap_and_lines() -> None:
    item = _charts_section()["symbols"][1]
    svg = charts.stock_chart(item, DAY)
    assert svg.startswith("<svg")
    assert svg.count('class="cd"') == 2
    assert svg.count('class="cu"') == 1
    assert 'class="fill fs"' in svg
    assert 'class="fill fb"' in svg
    assert 'class="vwap"' in svg
    assert 'class="ln-entry"' in svg
    assert 'class="ln-stop"' in svg
    assert "Sell 50 at 1,900" in svg
    assert 'aria-label="INFY: 3 one-minute bars' in svg


def test_stock_chart_without_bars_and_escaping() -> None:
    assert "No one-minute bars" in charts.stock_chart({"symbol": "X", "bars": []}, DAY)
    assert charts.bar_summary({"bars": []}) == {}
    item = _charts_section()["symbols"][0]
    svg = charts.stock_chart(item, DAY)
    assert "TCS<b>" not in svg
    assert "TCS&lt;b&gt;" in svg
    summary = charts.bar_summary(_charts_section()["symbols"][1])
    assert summary["bars"] == 3
    assert summary["last"] == Decimal("1896")


def test_stock_charts_section_puts_open_positions_first() -> None:
    html = render.page(DAY, NOW, _sections())
    assert "Traded stocks: one-minute charts" in html
    assert html.index('aria-label="INFY"') < html.index("TCS&lt;b&gt;")
    assert "Showing the first 2 stocks traded" in html
    empty = _sections()
    empty["stock_charts"] = {"symbols": []}
    assert "No stock was traded on this day." in render.page(DAY, NOW, empty)


def test_open_position_shows_signed_unrealised_pnl_whatever_its_state() -> None:
    html = render.page(DAY, NOW, _sections())
    # INFY: short 40 at 1900, last close 1896 -> +160 before charges
    assert "<dt>Unrealised before charges</dt><dd>160.00</dd>" in html
