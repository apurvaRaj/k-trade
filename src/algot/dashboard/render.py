"""Server-side HTML for the dashboard. Plain tables, no JavaScript, everything escaped."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from html import escape
from typing import Any

from algot.clock import IST

Section = dict[str, Any]

TITLES = {
    "status": "Today",
    "kite_login": "Kite login",
    "pnl": "P&L and venture stop (Rs)",
    "universe": "Universe and exclusions",
    "positions_orders": "Positions and orders",
    "incidents": "Incidents, alerts, reconciliation",
    "data_health": "Data and recording health",
    "disk": "Disk (host running the dashboard)",
}
ORDER = (
    "status",
    "kite_login",
    "pnl",
    "universe",
    "positions_orders",
    "incidents",
    "data_health",
    "disk",
)

CSS = (
    "body{font:14px system-ui,sans-serif;margin:1.2rem auto;max-width:1100px;padding:0 1rem}"
    "h1{font-size:1.3rem}h2{font-size:1.05rem;margin:1.4rem 0 .4rem}"
    "table{border-collapse:collapse;margin:.3rem 0}td,th{border:1px solid #ccc;padding:2px 8px;"
    "text-align:left;font-variant-numeric:tabular-nums}th{background:#f2f2f2}"
    ".err{color:#a00}.muted{color:#666}"
)


def fmt(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, datetime):
        return value.astimezone(IST).strftime("%d %b %H:%M:%S")
    if isinstance(value, Decimal):
        return f"{value:,.2f}"
    if isinstance(value, float):
        return f"{value:.4g}"
    if isinstance(value, dict):
        return ", ".join(f"{k}: {v}" for k, v in value.items()) or "-"
    return str(value)


def table(rows: list[dict[str, Any]], empty: str = "none") -> str:
    if not rows:
        return f'<p class="muted">{escape(empty)}</p>'
    cols = list(rows[0])
    head = "".join(f"<th>{escape(c)}</th>" for c in cols)
    body = "".join(
        "<tr>" + "".join(f"<td>{escape(fmt(r.get(c)))}</td>" for c in cols) + "</tr>" for r in rows
    )
    return f"<table><tr>{head}</tr>{body}</table>"


def kv(pairs: dict[str, Any]) -> str:
    rows = [{"item": k, "value": v} for k, v in pairs.items()]
    return table(rows)


def _status(s: Section) -> str:
    return (
        table(s["calendar"], "no calendar row for this day")
        + "<b>Runs</b>"
        + table(s["runs"], "no run started")
        + "<b>Session events</b>"
        + table(s["session_events"], "none yet")
    )


def _kite(s: Section) -> str:
    return kv({k: v for k, v in s.items()})


def _pnl(s: Section) -> str:
    summary = kv(
        {
            "net P&L, all days (estimated)": s["net_total"],
            "running costs": s["running_costs"],
            "venture stop used": s["venture_used"],
            "venture stop limit": s["venture_stop"],
            "headroom": s["venture_headroom"],
        }
    )
    return summary + "<b>Daily ledger</b>" + table(s["ledger"], "no ledger rows yet")


def _universe(s: Section) -> str:
    latest = s["latest"]
    head = (
        '<p class="muted">no universe recorded for this day</p>'
        if latest is None
        else kv(
            {
                "built at": latest["occurred_at"],
                "mode": latest["mode"],
                "members": latest["members"],
                "excluded": latest["excluded"],
                "exclusion reasons": latest["reasons"],
            }
        )
    )
    return head + table(s["members"], "no members")


def _positions_orders(s: Section) -> str:
    return (
        "<b>Positions</b>"
        + table(s["positions"], "no positions")
        + "<b>Orders</b>"
        + table(s["orders"], "no orders")
    )


def _incidents(s: Section) -> str:
    return (
        "<b>Alerts by severity and status</b>"
        + table(s["alerts"], "no alerts")
        + "<b>Reconciliations</b>"
        + table(s["reconciliations"], "none")
        + "<b>Events</b>"
        + table(s["events"], "no events")
    )


def _data(s: Section) -> str:
    return (
        "<b>Candles stored for the day</b>"
        + table(s["candles"], "no bars stored for this day")
        + "<b>Compliance evidence covered to</b>"
        + table(s["compliance_coverage"], "none loaded")
    )


def _disk(s: Section) -> str:
    return table(s["volumes"], "no path configured")


RENDER = {
    "status": _status,
    "kite_login": _kite,
    "pnl": _pnl,
    "universe": _universe,
    "positions_orders": _positions_orders,
    "incidents": _incidents,
    "data_health": _data,
    "disk": _disk,
}


def page(day: date, now: datetime, sections: dict[str, Section], *, static: bool = False) -> str:
    parts = [
        f"<!doctype html><meta charset=utf-8><title>AlgoT {day}</title><style>{CSS}</style>",
        f"<h1>AlgoT dashboard, {day:%a %d %b %Y}</h1>",
        f'<p class="muted">Read only. Generated {escape(fmt(now))} IST. '
        + ("Static snapshot: shows the database as it was when generated. " if static else "")
        + "Control stays in Telegram and the CLI.</p>",
    ]
    for name in ORDER:
        section = sections[name]
        parts.append(f"<h2>{escape(TITLES[name])}</h2>")
        if "error" in section:
            parts.append(f'<p class="err">unavailable ({escape(str(section["error"]))})</p>')
        else:
            parts.append(RENDER[name](section))
    return "".join(parts)
