"""Small HTML building blocks for the dashboard: formatting, badges, cells, tables.

Every value that comes from the data goes through ``escape``. Attribute values that are not
escaped text are numbers this module computes itself (widths, sort keys, epoch seconds).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, time
from decimal import Decimal
from html import escape
from typing import Any

from algot.clock import IST

Row = dict[str, Any]

# Columns whose values are states; shown as labelled badges coloured by meaning.
BADGE_COLS = {"status", "state", "broker_status", "outcome", "severity", "session_type", "type"}
# Long free text: allowed to wrap instead of widening the table.
WRAP_COLS = {"payload", "notes", "note", "reasons"}
# Code-like text: shown in the monospace face.
MONO_COLS = {"payload"}
GOOD = ("RUNNING", "VALID", "COMPLETE", "MATCH", "SENT", "NORMAL", "OK", "OPEN", "DONE")
WARN = (
    "PENDING",
    "WARN",
    "THIN",
    "PARTIAL",
    "STALE",
    "REFUSED",
    "SPECIAL",
    "RETRY",
    "MODIF",
    "HOLIDAY",
)
BAD = (
    "EXPIRED",
    "FAIL",
    "ERROR",
    "REJECT",
    "MISMATCH",
    "CRIT",
    "KILL",
    "BREAK",
    "INCIDENT",
    "HALT",
    "LATCH",
)

# Plain-language headers for database column names; the raw name stays in the title attribute.
LABELS = {
    "session_type": "Session",
    "open_time": "Opens",
    "close_time": "Closes",
    "started_at": "Started",
    "ended_at": "Ended",
    "occurred_at": "Time",
    "created_at": "Created",
    "opened_at": "Opened",
    "closed_at": "Closed",
    "trade_date": "Date",
    "run_mode": "Mode",
    "realised_pnl_est": "Realised (est.)",
    "charges_est": "Charges (est.)",
    "net_pnl_est": "Net (est.)",
    "pnl_broker": "Broker P&L",
    "pnl_contract_note": "Contract note",
    "peak_exposure": "Peak exposure",
    "peak_daily_loss": "Peak daily loss",
    "net_qty": "Net qty",
    "avg_entry": "Avg entry",
    "realised_pnl": "Realised",
    "net_pnl": "Net P&L",
    "filled_qty": "Filled",
    "limit_price": "Limit",
    "broker_status": "Broker status",
    "modify_count": "Modified",
    "atr_pct": "ATR %",
    "short_ok": "Short OK",
    "n": "Count",
    "last_bar": "Last bar",
    "covered_to": "Covered to",
    "free_gb": "Free GB",
    "used_pct": "Used %",
    "total_gb": "Total GB",
    "expires_at": "Expires",
    "qty": "Qty",
}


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


def label(col: str) -> str:
    return LABELS.get(col, col.replace("_", " ").capitalize())


def is_num(value: Any) -> bool:
    return isinstance(value, int | float | Decimal) and not isinstance(value, bool)


def as_dt(value: Any) -> datetime | None:
    """A datetime from a datetime or an ISO string; None for anything else."""
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None
    return None


def clock(value: Any, day: date | None = None, *, seconds: bool = True) -> str:
    """A timestamp as HH:MM(:SS) when it falls on ``day``, else 'DD Mon HH:MM'. Escaped."""
    dt = as_dt(value)
    if dt is None:
        return escape(fmt(value))
    local = dt.astimezone(IST) if dt.tzinfo else dt
    pattern = "%H:%M:%S" if seconds else "%H:%M"
    if day is None or local.date() != day:
        pattern = "%d %b %H:%M"
    return escape(local.strftime(pattern))


def time_tag(value: Any, day: date | None = None, *, seconds: bool = True) -> str:
    """A <time> element: short text, full timestamp in the tooltip."""
    dt = as_dt(value)
    if dt is None:
        return escape(fmt(value))
    full = escape(fmt(dt) if dt.tzinfo else dt.strftime("%d %b %H:%M:%S"))
    raw = f" ({escape(value)})" if isinstance(value, str) else ""
    return (
        f'<time datetime="{escape(dt.isoformat())}" title="{full} IST{raw}">'
        f"{clock(dt, day, seconds=seconds)}</time>"
    )


def tone(value: Any) -> str:
    """'good', 'warn', 'bad' or '' for a state-like value, by keyword."""
    text = str(value).upper()
    for word in BAD:
        if word in text:
            return "bad"
    for word in WARN:
        if word in text:
            return "warn"
    return "good" if any(text.startswith(w) for w in GOOD) else ""


def badge(value: Any) -> str:
    if value is None:
        return '<span class="dim">-</span>'
    return f'<span class="b {tone(value)}">{escape(fmt(value))}</span>'


def signed(value: Any) -> str:
    """A P&L figure with an explicit sign and colour; the sign carries the meaning."""
    if not is_num(value):
        return escape(fmt(value))
    text = escape(fmt(value))
    if value > 0:
        return f'<span class="pos">+{text}</span>'
    if value < 0:
        return f'<span class="neg">{text}</span>'
    return f'<span class="dim">{text}</span>'


def is_pnl(col: str) -> bool:
    return "pnl" in col or "p&l" in col.lower() or col.endswith("_loss")


def cell(col: str, value: Any, day: date | None = None) -> str:
    """The inner HTML of one table cell, escaped."""
    if value is None:
        return '<span class="dim">-</span>'
    if col in BADGE_COLS:
        return badge(value)
    if isinstance(value, bool):
        return "yes" if value else '<span class="dim">no</span>'
    if is_pnl(col):
        return signed(value)
    if isinstance(value, datetime):
        return time_tag(value, day)
    if isinstance(value, time):
        return escape(value.strftime("%H:%M") if value.second == 0 else value.isoformat())
    return escape(fmt(value))


def sort_key(value: Any) -> str:
    """A numeric sort key for the optional table sort; empty when the text sorts fine."""
    if is_num(value):
        return f"{float(value):.10g}"
    dt = as_dt(value) if not isinstance(value, str) else None
    if dt is not None:
        return f"{dt.timestamp():.0f}"
    return ""


def table(
    rows: list[Row],
    empty: str = "none",
    *,
    scroll: bool = False,
    day: date | None = None,
    tid: str = "",
    extra: dict[str, Callable[[Row], str]] | None = None,
    stack: bool = False,
) -> str:
    """A data table. ``extra`` maps a column to a function giving computed HTML for its cell.

    ``stack`` lets narrow screens show each row as a card (CSS only; each cell carries its
    column label in ``data-label``). Wide screens show the same table either way.
    """
    if not rows:
        return f'<p class="empty">{escape(empty)}</p>'
    cols = list(rows[0])
    numeric = {c for c in cols if any(is_num(r.get(c)) for r in rows)}

    def cls(c: str) -> str:
        names = []
        if c in numeric:
            names.append("n")
        if c in WRAP_COLS:
            names.append("txt")
        if c in MONO_COLS:
            names.append("mono")
        return f' class="{" ".join(names)}"' if names else ""

    head = "".join(
        f'<th scope="col"{" class=n" if c in numeric else ""} title="{escape(c)}">'
        f"{escape(label(c))}</th>"
        for c in cols
    )
    body = []
    for r in rows:
        tds = []
        for c in cols:
            key = sort_key(r.get(c))
            attr = f' data-v="{key}"' if key else ""
            fn = (extra or {}).get(c)
            inner = fn(r) if fn else cell(c, r.get(c), day)
            if stack:
                attr += f' data-label="{escape(label(c))}"'
            tds.append(f"<td{cls(c)}{attr}>{inner}</td>")
        body.append("<tr>" + "".join(tds) + "</tr>")
    wrap = "tw scroll" if scroll else "tw"
    ident = f' id="{escape(tid)}"' if tid else ""
    return (
        f'<div class="{wrap}" tabindex="0">'
        f'<table class="sortable{" stack" if stack else ""}"{ident}>'
        f"<thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table></div>"
    )


def kv(pairs: dict[str, Any], day: date | None = None) -> str:
    """Key-value pairs as a definition list."""
    items = "".join(
        f"<div><dt>{escape(label(str(k)))}</dt><dd>{kv_value(str(k), v, day)}</dd></div>"
        for k, v in pairs.items()
    )
    return f'<dl class="kv">{items}</dl>'


def kv_value(key: str, value: Any, day: date | None) -> str:
    if isinstance(value, str) and as_dt(value) is not None and key.endswith("_at"):
        return time_tag(value, day)
    return cell(key, value, day)


def pct(part: Any, whole: Any) -> float | None:
    if not (is_num(part) and is_num(whole)) or whole <= 0:
        return None
    return max(0.0, min(100.0, float(part) / float(whole) * 100))


def level(value: float | None, warn_at: float, bad_at: float) -> str:
    if value is None:
        return ""
    return "bad" if value >= bad_at else "warn" if value >= warn_at else "good"


def meter(value: float | None, lvl: str = "", *, label_text: str = "") -> str:
    """A horizontal bar; the percentage is computed here, never taken as text from data."""
    if value is None:
        return ""
    aria = f' role="img" aria-label="{escape(label_text)}"' if label_text else ' aria-hidden="true"'
    return f'<div class="bar {lvl}"{aria}><i style="width:{value:.1f}%"></i></div>'


def h3(text: str, count: int | None = None) -> str:
    tail = f' <span class="count">{count}</span>' if count is not None else ""
    return f"<h3>{escape(text)}{tail}</h3>"


def err(name: Any) -> str:
    return f'<p class="err">{icon("alert")}unavailable ({escape(str(name))})</p>'


ICONS = {
    "pulse": '<path d="M3 12h4l2.5-6 4 12 2.5-6H21"/>',
    "clock": '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
    "layers": '<path d="M12 4 3.5 8.5 12 13l8.5-4.5z"/><path d="m3.5 13 8.5 4.5 8.5-4.5"/>',
    "chart": '<path d="M4 19.5h16"/><path d="M7 16v-5M12 16V7M17 16v-8"/>',
    "bell": '<path d="M6 16.5V11a6 6 0 0 1 12 0v5.5l1.5 1.5h-15z"/><path d="M10 20.5h4"/>',
    "grid": '<rect x="4" y="4" width="6.5" height="6.5" rx="1.5"/>'
    '<rect x="13.5" y="4" width="6.5" height="6.5" rx="1.5"/>'
    '<rect x="4" y="13.5" width="6.5" height="6.5" rx="1.5"/>'
    '<rect x="13.5" y="13.5" width="6.5" height="6.5" rx="1.5"/>',
    "db": '<ellipse cx="12" cy="6" rx="7.5" ry="2.8"/>'
    '<path d="M4.5 6v12c0 1.5 3.4 2.8 7.5 2.8s7.5-1.3 7.5-2.8V6"/>'
    '<path d="M4.5 12c0 1.5 3.4 2.8 7.5 2.8s7.5-1.3 7.5-2.8"/>',
    "key": '<circle cx="8" cy="14" r="4"/><path d="m11 11 8-8M16 6l2.5 2.5"/>',
    "lock": '<rect x="5" y="10.5" width="14" height="10" rx="2.5"/>'
    '<path d="M8.5 10.5V8a3.5 3.5 0 0 1 7 0v2.5"/>',
    "alert": '<path d="M12 4 2.8 19.5h18.4z"/><path d="M12 10v4.5M12 17.2v.1"/>',
    "check": '<circle cx="12" cy="12" r="8.5"/><path d="m8.2 12.2 2.6 2.6 5-5.2"/>',
    "x": '<circle cx="12" cy="12" r="8.5"/><path d="m9 9 6 6m0-6-6 6"/>',
    "dot": '<circle cx="12" cy="12" r="8.5"/><path d="M8 12h8"/>',
    "left": '<path d="m14.5 6-6 6 6 6"/>',
    "right": '<path d="m9.5 6 6 6-6 6"/>',
    "disk": '<rect x="3.5" y="6" width="17" height="12" rx="2.5"/><path d="M7 14h.1M10 14h7"/>',
}


def icon(name: str, cls: str = "i") -> str:
    return (
        f'<svg class="{cls}" viewBox="0 0 24 24" aria-hidden="true" focusable="false">'
        f"{ICONS[name]}</svg>"
    )


TONE_ICON = {"good": "check", "warn": "alert", "bad": "x", "": "dot"}
