"""Server-side HTML for the dashboard (ADR-0024): read only, everything escaped.

Layout: a navigation rail, a top bar with the day and the generation time, then the overview
(health checks, venture-stop runway, today's counts), the session timeline and one panel per
section. Every figure in a chart or tile is also in a table or list on the page. A small inline
script (``assets.JS``) adds sort, filter, relative times and an opt-in auto-refresh; without it
the page shows everything.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from html import escape
from typing import Any

from algot.clock import IST
from algot.dashboard import charts, health
from algot.dashboard.assets import CSS, JS
from algot.dashboard.ui import (
    TONE_ICON,
    as_dt,
    badge,
    cell,
    err,
    fmt,
    h3,
    icon,
    is_num,
    kv,
    kv_value,
    label,
    level,
    meter,
    signed,
    table,
    time_tag,
    tone,
)

__all__ = [
    "CSS",
    "MARK",
    "ORDER",
    "TITLES",
    "badge",
    "cell",
    "fmt",
    "page",
    "signed",
    "table",
    "tone",
]

Section = dict[str, Any]

TITLES = {
    "status": "Session",
    "kite_login": "Kite login",
    "pnl": "P&L and venture stop (Rs)",
    "universe": "Universe and exclusions",
    "positions_orders": "Positions and orders",
    "stock_charts": "Traded stocks: one-minute charts",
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
    "stock_charts",
    "incidents",
    "data_health",
    "disk",
)
# Navigation: anchor, label, icon, sections whose errors or checks flag the link.
NAV = (
    ("overview", "Overview", "pulse", ()),
    ("positions_orders", "Trading", "layers", ("positions_orders",)),
    ("stock_charts", "Charts", "chart", ("stock_charts",)),
    ("session", "Session", "key", ("status", "kite_login")),
    ("pnl", "P&L", "chart", ("pnl",)),
    ("incidents", "Incidents", "bell", ("incidents",)),
    ("universe", "Universe", "grid", ("universe",)),
    ("data", "Data and disk", "db", ("data_health", "disk")),
)
SECTION_ICON = {
    "status": "clock",
    "kite_login": "key",
    "pnl": "chart",
    "universe": "grid",
    "positions_orders": "layers",
    "stock_charts": "chart",
    "incidents": "bell",
    "data_health": "db",
    "disk": "disk",
}

MARK = (
    '<svg width="30" height="30" viewBox="0 0 30 30" aria-hidden="true">'
    '<rect x=".75" y=".75" width="28.5" height="28.5" rx="9" fill="rgba(170,183,255,.12)" '
    'stroke="rgba(170,183,255,.45)" stroke-width="1.2"/><path d="M7.5 19.5l4.6-5.2 3.8 3.4 '
    '6.6-7.7" fill="none" stroke="#aab7ff" stroke-width="2" stroke-linecap="round" '
    'stroke-linejoin="round"/></svg>'
)


def _ok(s: Section | None) -> bool:
    return isinstance(s, dict) and "error" not in s


def _panel(name: str, body: str, *, cls: str = "", meta: str = "", title: str = "") -> str:
    head = escape(title or TITLES.get(name, name))
    meta_html = f'<span class="meta">{meta}</span>' if meta else ""
    return (
        f'<section class="panel {cls}" id="{name}" aria-labelledby="h-{name}">'
        f'<div class="ph">{icon(SECTION_ICON.get(name, "pulse"))}'
        f'<h2 id="h-{name}">{head}</h2>{meta_html}</div>{body}</section>'
    )


def _section(name: str, sections: dict[str, Section], day: date, now: datetime, cls: str) -> str:
    s = sections.get(name)
    if not isinstance(s, dict):
        return _panel(name, err("missing"), cls=cls)
    if "error" in s:
        return _panel(name, err(s["error"]), cls=cls)
    body, meta = RENDER[name](s, day, now)
    return _panel(name, body, cls=cls, meta=meta)


# Section bodies: each returns (body html, header meta html). -------------------------------------


def _facts(pairs: dict[str, Any], day: date) -> str:
    """Key values as a row of small tiles; same escaping as ``kv``."""
    items = "".join(
        f"<div><dt>{escape(label(str(k)))}</dt><dd>{kv_value(str(k), v, day)}</dd></div>"
        for k, v in pairs.items()
    )
    return f'<dl class="facts">{items}</dl>'


def _status(s: Section, day: date, now: datetime) -> tuple[str, str]:
    cal = s.get("calendar") or []
    cal_html = _facts(cal[0], day) if len(cal) == 1 else table(cal, "no calendar row for this day")
    runs, events = s.get("runs") or [], s.get("session_events") or []
    body = (
        h3("Calendar")
        + cal_html
        + h3("Runs", len(runs))
        + table(runs, "no run started", day=day)
        + h3("Session events", len(events))
        + table(events, "none yet", day=day)
    )
    n = len(runs)
    return body, f"{n} run{'' if n == 1 else 's'}"


def _kite(s: Section, day: date, now: datetime) -> tuple[str, str]:
    state = s.get("state")
    lead = f'<p class="kite-state">{badge(state)}'
    expires = as_dt(s.get("expires_at"))
    if expires and expires.tzinfo:
        left = expires - now
        when = expires.astimezone(IST).strftime("%d %b %H:%M")
        if left.total_seconds() > 0:
            h, rem = divmod(int(left.total_seconds()) // 60, 60)
            lead += f" <span>expires {escape(when)} IST, in {h} h {rem} min</span>"
        else:
            lead += f" <span>expired {escape(when)} IST</span>"
    lead += "</p>"
    return lead + _token_life(s, now) + kv(s, day), ""


def _token_life(s: Section, now: datetime) -> str:
    """How much of the token's life (login to expiry) has passed, from the section's own times."""
    start, end = as_dt(s.get("occurred_at")), as_dt(s.get("expires_at"))
    if not (start and end and start.tzinfo and end.tzinfo) or end <= start:
        return ""
    used = max(0.0, min(100.0, (now - start) / (end - start) * 100))
    lvl = level(used, 75, 100)
    return (
        '<div class="life"><p><span>Token life used</span>'
        f"<span>{used:.0f}%</span></p>"
        + meter(used, lvl, label_text=f"Token life {used:.0f}% used")
        + "</div>"
    )


def _pnl(s: Section, day: date, now: datetime) -> tuple[str, str]:
    ledger = s.get("ledger") or []
    body = (
        charts.pnl_bars(ledger, day)
        + h3("Daily ledger", len(ledger))
        + table(ledger, "no ledger rows yet", day=day, tid="t-ledger")
    )
    return body, f"last {len(ledger)} ledger rows"


def _universe(s: Section, day: date, now: datetime) -> tuple[str, str]:
    latest = s.get("latest")
    members = s.get("members") or []
    meta = ""
    if latest is None:
        head = '<p class="empty">no universe recorded for this day</p>'
    else:
        meta = f"built {time_tag(latest.get('occurred_at'), day)}"
        facts = "".join(
            f"<div><dt>{escape(k)}</dt><dd>{v}</dd></div>"
            for k, v in (
                ("Members", escape(fmt(latest.get("members")))),
                ("Excluded", escape(fmt(latest.get("excluded")))),
                ("Mode", escape(fmt(latest.get("mode")))),
                ("Built at", time_tag(latest.get("occurred_at"), day)),
            )
        )
        reasons = latest.get("reasons")
        head = (
            f'<dl class="facts">{facts}</dl>'
            + charts.split(latest.get("members"), latest.get("excluded"))
            + h3("Exclusion reasons")
            + (charts.reasons(reasons) or kv({"exclusion reasons": reasons}))
        )
    if not members:
        return head + h3("Members") + table(members, "no members"), meta
    return (
        head
        + f"<details><summary>Members ({len(members)} shown)</summary>"
        + '<div class="tools" data-filter="t-members" data-label="Filter members"></div>'
        + table(members, tid="t-members")
        + "</details>",
        meta,
    )


def _positions_orders(s: Section, day: date, now: datetime) -> tuple[str, str]:
    pos, orders = s.get("positions") or [], s.get("orders") or []
    body = (
        h3("Positions", len(pos))
        + table(pos, "no positions", day=day, tid="t-positions", stack=True)
        + h3("Orders", len(orders))
        + table(orders, "no orders", day=day, tid="t-orders", extra={"filled_qty": charts.fill})
    )
    n_open = sum(1 for p in pos if str(p.get("state", "")).upper() == "OPEN")
    return body, f"{n_open} open · {len(orders)} orders"


def _stock_charts(s: Section, day: date, now: datetime) -> tuple[str, str]:
    symbols = s.get("symbols") or []
    if not symbols:
        return '<p class="empty">No stock was traded on this day.</p>', "0 stocks"
    open_first = sorted(
        symbols,
        key=lambda i: (
            not any(str(p.get("state", "")).upper() == "OPEN" for p in i.get("positions") or [])
        ),
    )
    cards = []
    for item in open_first:
        sym = escape(str(item.get("symbol", "")))
        summary = charts.bar_summary(item)
        last = summary.get("last")
        facts: dict[str, Any] = dict(summary)
        pos = (item.get("positions") or [None])[-1]
        if pos:
            facts["position"] = (
                f"{fmt(pos.get('side'))} {fmt(pos.get('net_qty'))} at {fmt(pos.get('avg_entry'))}, "
                f"{fmt(pos.get('state'))}"
            )
            qty, entry = pos.get("net_qty"), pos.get("avg_entry")
            if (
                str(pos.get("state", "")).upper() == "OPEN"
                and is_num(qty)
                and is_num(entry)
                and is_num(last)
            ):
                facts["unrealised_before_charges"] = (last - entry) * qty
            else:
                facts["net_pnl"] = pos.get("net_pnl")
        cards.append(
            f'<article class="card sc-card" aria-label="{sym}"><h3>{sym}</h3>'
            f"{charts.stock_chart(item, day)}{_facts(facts, day)}</article>"
        )
    note = (
        '<p class="note">Closed one-minute bars from the database, so a chart trails the market '
        "by about a minute. Triangles are fills (up = buy, down = sell), the dotted line is the "
        "entry, the dashed line a working exit order and the thin line the day's VWAP.</p>"
    )
    more = (
        f'<p class="note">Showing the first {len(symbols)} stocks traded; the rest are in the '
        "orders table.</p>"
        if s.get("truncated")
        else ""
    )
    return note + f'<div class="sc-grid">{"".join(cards)}</div>' + more, f"{len(symbols)} stocks"


def _incidents(s: Section, day: date, now: datetime) -> tuple[str, str]:
    alerts, recs, events = (
        s.get("alerts") or [],
        s.get("reconciliations") or [],
        s.get("events") or [],
    )
    tools = (
        '<div class="tools" data-filter="t-events" data-label="Filter events"></div>'
        if len(events) > 1
        else ""
    )
    body = (
        '<div class="pair inc"><div>'
        + h3("Alerts by severity and status")
        + table(alerts, "no alerts", day=day)
        + h3("Reconciliations", len(recs))
        + table(recs, "none", day=day)
        + "</div><div>"
        + h3("Events", len(events))
        + tools
        + table(events, "no events", scroll=True, day=day, tid="t-events", stack=True)
        + "</div></div>"
    )
    return body, f"{len(events)} events"


def _covered(day: date) -> Any:
    """Cell for 'covered to': the date plus how far it is behind the page's day."""

    def cell_html(r: dict[str, Any]) -> str:
        cov = r.get("covered_to")
        if not isinstance(cov, date):
            return escape(fmt(cov))
        behind = (day - cov).days
        word = "current" if behind <= 0 else f"{behind} day{'s' if behind > 1 else ''} behind"
        t = "good" if behind <= 0 else "warn" if behind > 1 else ""
        return f'{escape(fmt(cov))} <span class="b {t}">{escape(word)}</span>'

    return cell_html


def _data(s: Section, day: date, now: datetime) -> tuple[str, str]:
    candles, cov = s.get("candles") or [], s.get("compliance_coverage") or []
    body = (
        h3("Candles stored for the day")
        + table(candles, "no bars stored for this day", day=day)
        + h3("Compliance evidence covered to")
        + table(cov, "none loaded", day=day, extra={"covered_to": _covered(day)}, stack=True)
    )
    return body, ""


def _disk(s: Section, day: date, now: datetime) -> tuple[str, str]:
    out = []
    for v in s.get("volumes") or []:
        path = escape(str(v.get("path")))
        if "error" in v:
            out.append(f"<h3>{path}</h3>{err(v['error'])}")
            continue
        used = v.get("used_pct")
        lvl = level(float(used), 75, 90) if is_num(used) else ""
        out.append(
            f'<h3>{path}</h3><div class="vol"><p class="kpi">{escape(fmt(v.get("free_gb")))}'
            f"<small>GB free</small></p><span>{escape(fmt(used))}% used of "
            f"{escape(fmt(v.get('total_gb')))} GB</span></div>"
            + meter(float(used) if is_num(used) else None, lvl, label_text=f"{fmt(used)}% used")
        )
    vols = s.get("volumes") or []
    if not vols:
        return '<p class="empty">no path configured</p>', ""
    return "".join(out) + h3("Volumes", len(vols)) + table(vols, "no path configured"), ""


RENDER = {
    "status": _status,
    "kite_login": _kite,
    "pnl": _pnl,
    "universe": _universe,
    "positions_orders": _positions_orders,
    "stock_charts": _stock_charts,
    "incidents": _incidents,
    "data_health": _data,
    "disk": _disk,
}


# Overview -----------------------------------------------------------------------------------


def _verdict(sections: dict[str, Section], day: date, now: datetime) -> str:
    items = health.checks(sections, day, now)
    t, headline = health.verdict(items)
    rows = "".join(
        f'<li class="{c.tone}"><a href="#{c.key}">{icon(TONE_ICON[c.tone])}'
        f"<b>{escape(c.name)}</b><span>{escape(c.text)}</span></a></li>"
        for c in items
    )
    word = {"good": "clear", "warn": "watch", "bad": "problem", "": "info"}
    counts = {k: sum(1 for c in items if c.tone == k) for k in ("good", "warn", "bad")}
    legend = " · ".join(
        f"{n} {word[k]}{'s' if k == 'bad' and n != 1 else ''}" for k, n in counts.items()
    )
    return (
        '<section class="panel verdict-p s12" aria-labelledby="h-health">'
        f'<div class="ph">{icon("pulse")}<h2 id="h-health">System health</h2>'
        f'<span class="meta">{escape(legend)}</span></div>'
        f'<div class="verdict"><span class="orb {t}">{icon(TONE_ICON[t])}</span>'
        f"<p>{escape(headline)}<small>{len(items)} checks from the sections below; "
        "select one to jump to it</small></p></div>"
        f'<ul class="checks">{rows}</ul></section>'
    )


def _runway(s: Section | None) -> str:
    head = f'<div class="ph">{icon("chart")}<h2 id="h-runway">Venture stop</h2></div>'
    if not _ok(s) or s is None:
        name = s.get("error") if isinstance(s, dict) else "missing"
        body = err(name)
    else:
        used: Any = s.get("venture_used")
        stop: Any = s.get("venture_stop")
        costs: Any = s.get("running_costs")
        net: Any = s.get("net_total")
        share = (
            f" ({float(used) / float(stop) * 100:.1f}%)"
            if is_num(used) and is_num(stop) and stop > 0
            else ""
        )
        eq = ""
        if is_num(costs) and is_num(net) and is_num(used) and Decimal(costs) - Decimal(net) == used:
            eq = f" = running costs {escape(fmt(costs))} minus net P&amp;L {signed(net)}"
        body = (
            '<div class="kpi-k">Headroom</div>'
            f'<p class="kpi">{escape(fmt(s.get("venture_headroom")))}'
            f"<small>Rs left of {escape(fmt(stop))}</small></p>"
            + charts.runway(s)
            + f'<p class="eq">Used <b>{escape(fmt(used))}</b>{share}{eq}</p>'
            '<dl class="mini-stats">'
            f"<div><dt>Net P&amp;L, all days (est.)</dt><dd>{signed(net)}</dd></div>"
            f"<div><dt>Running costs</dt><dd>{escape(fmt(costs))}</dd></div></dl>"
        )
    return f'<section class="panel runway-p s6" aria-labelledby="h-runway">{head}{body}</section>'


def _today(sections: dict[str, Section], day: date) -> str:
    def item(k: str, v: str, sub: str) -> str:
        return f"<div><dt>{escape(k)}</dt><dd>{v}<small>{sub}</small></dd></div>"

    def na(s: Section | None) -> tuple[str, str]:
        name = s.get("error") if isinstance(s, dict) else "missing"
        return '<span class="dim">n/a</span>', f"unavailable ({escape(str(name))})"

    out = []
    pnl = sections.get("pnl")
    if _ok(pnl) and pnl is not None:
        rows = [r for r in pnl.get("ledger") or [] if r.get("trade_date") == day]
        if rows:
            net = sum(
                (Decimal(str(r["net_pnl_est"])) for r in rows if is_num(r.get("net_pnl_est"))),
                Decimal(0),
            )
            trades = sum(r["trades"] for r in rows if is_num(r.get("trades")))
            out.append(item("Net P&L today (est.)", signed(net), f"{fmt(trades)} trades, ledger"))
        else:
            out.append(
                item("Net P&L today (est.)", '<span class="dim">-</span>', "no ledger row yet")
            )
    else:
        out.append(item("Net P&L today (est.)", *na(pnl)))
    po = sections.get("positions_orders")
    if _ok(po) and po is not None:
        pos, orders = po.get("positions") or [], po.get("orders") or []
        n_open = sum(1 for p in pos if str(p.get("state", "")).upper() == "OPEN")
        out.append(item("Open positions", str(n_open), f"{len(pos)} opened today"))
        filled = sum(
            1
            for o in orders
            if is_num(o.get("qty")) and is_num(o.get("filled_qty")) and o["filled_qty"] >= o["qty"]
        )
        out.append(item("Orders", str(len(orders)), f"{filled} fully filled"))
    else:
        out.append(item("Open positions", *na(po)))
        out.append(item("Orders", *na(po)))
    uni = sections.get("universe")
    latest = uni.get("latest") if _ok(uni) and uni is not None else None
    if latest:
        sub = f"{escape(fmt(latest.get('excluded')))} excluded"
        out.append(item("Universe", escape(fmt(latest.get("members"))), sub))
    elif _ok(uni):
        out.append(item("Universe", '<span class="dim">-</span>', "not built"))
    else:
        out.append(item("Universe", *na(uni)))
    return (
        '<section class="panel today-p s6" aria-labelledby="h-today">'
        f'<div class="ph">{icon("clock")}<h2 id="h-today">Today</h2></div>'
        f'<dl class="today">{"".join(out)}</dl></section>'
    )


def _timeline(sections: dict[str, Section], day: date, now: datetime) -> str:
    return (
        '<section class="panel s12" id="timeline" aria-labelledby="h-timeline">'
        f'<div class="ph">{icon("clock")}<h2 id="h-timeline">Session timeline</h2>'
        '<span class="meta">hover or focus a mark for details; all values are in the tables '
        "below</span></div>" + charts.timeline(sections, day, now) + "</section>"
    )


# Page ---------------------------------------------------------------------------------------


def _nav(sections: dict[str, Section], day: date, now: datetime) -> str:
    checks = health.checks(sections, day, now)
    links = []
    for anchor, text, ic, names in NAV:
        tones = [c.tone for c in checks if c.key in names]
        tones += ["bad" for n in names if not _ok(sections.get(n))]
        worst = "bad" if "bad" in tones else "warn" if "warn" in tones else ""
        flag = ""
        if worst:
            word = "problem" if worst == "bad" else "needs a look"
            flag = f'<span class="flag {worst}" role="img" aria-label="{word}"></span>'
        links.append(f'<li><a href="#{anchor}">{icon(ic)}{escape(text)}{flag}</a></li>')
    return f'<ul class="nav">{"".join(links)}</ul>'


def _notice(now: datetime, static: bool) -> str:
    return (
        f"Read only. Generated {escape(fmt(now))} IST. "
        + ("Static snapshot: shows the database as it was when generated. " if static else "")
        + "Control stays in Telegram and the CLI."
    )


def _topbar(day: date, now: datetime, static: bool) -> str:
    daynav = ""
    if not static:
        prev, nxt = day - timedelta(days=1), day + timedelta(days=1)
        daynav = (
            '<nav class="daynav" aria-label="Day">'
            f'<a rel="prev" href="/?day={prev:%Y-%m-%d}" title="Previous day ([)">'
            f'{icon("left")}<span class="sr">Previous day, {prev:%d %b}</span></a>'
            f'<a rel="next" href="/?day={nxt:%Y-%m-%d}" title="Next day (])">'
            f'{icon("right")}<span class="sr">Next day, {nxt:%d %b}</span></a></nav>'
        )
    chip = (
        f'<span class="chip" title="Shows the database as it was when generated">'
        f"{icon('lock')}Static snapshot</span>"
        if static
        else f'<span class="chip" title="Control stays in Telegram and the CLI">{icon("lock")}'
        "Read only</span>"
    )
    stamp = now.astimezone(IST).strftime("%d %b %H:%M:%S")
    return (
        '<header class="topbar">'
        f"<h1>{day:%a %d %b %Y}<small>Daily operations</small></h1>{daynav}"
        f'<div class="bar-meta"><span class="gen" data-epoch="{now.timestamp():.0f}">'
        f'Generated {escape(stamp)} IST<span class="ago"></span></span>'
        f'<span id="refresh"></span>{chip}</div></header>'
    )


def page(day: date, now: datetime, sections: dict[str, Section], *, static: bool = False) -> str:
    items = health.checks(sections, day, now)
    t, _ = health.verdict(items)
    st = sections.get("status")
    running = (
        _ok(st)
        and st is not None
        and bool(st.get("runs"))
        and tone(st["runs"][0].get("status")) == "good"
    )
    live = " live" if running and not static and now.astimezone(IST).date() == day else ""
    parts = [
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="color-scheme" content="dark">'
        f"<title>AlgoT {day} · {escape(health.verdict(items)[1])}</title>"
        f"<style>{CSS}</style></head>"
        f'<body class="v-{t}{live}" data-static="{1 if static else 0}">'
        '<a class="skip" href="#main">Skip to content</a><div class="shell">',
        '<aside class="rail" aria-label="Sections">'
        f'<div class="brand">{MARK}<span class="word">AlgoT<small>Operations</small></span></div>'
        f'<nav aria-label="Sections">{_nav(sections, day, now)}</nav>'
        f'<div class="rail-foot"><b>{icon("lock")}Read only</b>'
        "Kill, pause and flatten stay in Telegram and the CLI.</div></aside>",
        '<div class="page">',
        _topbar(day, now, static),
        '<main id="main">',
        '<section class="s12 overview" id="overview" aria-label="Overview"><div class="sub">',
        _verdict(sections, day, now),
        _runway(sections.get("pnl")),
        _today(sections, day),
        "</div></section>",
        _timeline(sections, day, now),
        _section("positions_orders", sections, day, now, "s12"),
        _section("stock_charts", sections, day, now, "s12"),
        '<div class="sub s12" id="session">',
        _section("kite_login", sections, day, now, "s4"),
        _section("status", sections, day, now, "s8"),
        "</div>",
        _section("pnl", sections, day, now, "s12"),
        _section("incidents", sections, day, now, "s12"),
        _section("universe", sections, day, now, "s7"),
        '<div class="col s5" id="data">',
        _section("data_health", sections, day, now, ""),
        _section("disk", sections, day, now, ""),
        "</div>",
        "</main>",
        f"<footer><p>{_notice(now, static)}</p></footer>",
        f"</div></div><script>{JS}</script></body></html>",
    ]
    return "".join(parts)
