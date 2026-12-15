"""Server-side HTML for the dashboard. Plain tables, no JavaScript, everything escaped.

The page is one dark, read-only ops view: a summary strip of values already in the sections,
then one card per section. Every value from the data goes through ``escape``.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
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

# Card placement on the 12-column grid, in page order (ORDER stays the logical order).
LAYOUT = (
    (("status",), "c7"),
    (("kite_login",), "c5"),
    (("pnl",), "c12"),
    (("positions_orders",), "c12"),
    (("incidents",), "c12"),
    (("universe",), "c7"),
    (("data_health", "disk"), "c5"),
)
NAV = (
    ("pnl", "P&L"),
    ("positions_orders", "Positions"),
    ("incidents", "Incidents"),
    ("universe", "Universe"),
    ("data_health", "Data"),
    ("status", "Today"),
)

CSS = """
:root{color-scheme:dark;
--bg:#0e1116;--panel:#151a21;--panel2:#1b212a;--line:#262e39;--line2:#323c49;
--text:#e7ebf0;--muted:#9ba6b4;--faint:#7f8a99;--accent:#6cc6d9;
--good:#58c98f;--warn:#e3b450;--bad:#f2766f;
--sans:ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",sans-serif;
--mono:ui-monospace,"SF Mono","Cascadia Mono",Menlo,Consolas,"DejaVu Sans Mono",monospace;
--r:8px;--r2:5px}
*{box-sizing:border-box}
html{background:var(--bg);scrollbar-color:var(--line2) var(--bg);scroll-padding-top:64px}
body{margin:0;color:var(--text);font:15px/1.45 var(--sans);font-variant-numeric:tabular-nums;
-webkit-font-smoothing:antialiased}
::selection{background:#2b5d68;color:#fff}
a{color:var(--accent);text-underline-offset:3px}
a:focus-visible{outline:2px solid var(--accent);outline-offset:2px;border-radius:3px}
.wrap{max-width:1560px;margin:0 auto;padding:0 28px}
.top{position:sticky;top:0;z-index:2;background:rgba(14,17,22,.94);
border-bottom:1px solid var(--line)}
.top .wrap{display:flex;align-items:center;gap:28px;height:52px}
.brand{display:flex;align-items:center;gap:9px;font-weight:650;letter-spacing:.01em;
white-space:nowrap}
.brand svg{display:block}
.brand small{color:var(--faint);font:500 12px var(--mono)}
nav{display:flex;gap:4px;overflow-x:auto}
nav a{color:var(--muted);text-decoration:none;font-size:13.5px;padding:5px 10px;
border-radius:var(--r2);white-space:nowrap}
nav a:hover{color:var(--text);background:var(--panel2)}
.ro{margin-left:auto;display:flex;align-items:center;gap:8px;color:var(--muted);font-size:13px;
white-space:nowrap}
.dot{width:7px;height:7px;border-radius:50%;background:var(--faint)}
.head{display:flex;flex-wrap:wrap;align-items:flex-end;justify-content:space-between;
gap:8px 24px;padding:26px 0 18px}
h1{margin:0;font-size:26px;font-weight:650;letter-spacing:-.015em;line-height:1.15}
h1 span{color:var(--muted);font-weight:500}
.note{margin:6px 0 0;color:var(--muted);font-size:13.5px;max-width:80ch}
.daynav{display:flex;gap:6px;font-size:13.5px}
.daynav a{padding:5px 11px;border:1px solid var(--line2);border-radius:var(--r2);
text-decoration:none;color:var(--muted)}
.daynav a:hover{color:var(--text);border-color:var(--faint)}
.tiles{display:grid;grid-template-columns:repeat(8,minmax(0,1fr));gap:1px;
background:var(--line);border:1px solid var(--line);border-radius:var(--r);overflow:hidden;
margin-bottom:22px}
.tile{background:var(--panel);padding:13px 16px 14px;min-width:0}
.tile.w2{grid-column:span 2}
.tile.alarm{background:#241718}
.tile.alarm .k{color:var(--bad)}
.tile .k{color:var(--muted);font-size:12.5px;margin-bottom:6px}
.tile .v{font:600 21px/1.2 var(--mono);letter-spacing:-.02em;white-space:nowrap;
overflow:hidden;text-overflow:ellipsis}
.tile .s{color:var(--faint);font:12px/1.4 var(--mono);margin-top:6px}
.grid{display:grid;grid-template-columns:repeat(12,minmax(0,1fr));gap:18px;padding-bottom:48px;
align-items:start}
.c3{grid-column:span 3}.c4{grid-column:span 4}.c5{grid-column:span 5}
.c7{grid-column:span 7}.c12{grid-column:span 12}
.stack{display:grid;gap:18px;min-width:0}
.card{background:var(--panel);border:1px solid var(--line);border-radius:var(--r);min-width:0;
padding:16px 18px 18px}
h2{margin:0 0 12px;font-size:15.5px;font-weight:600;letter-spacing:.005em}
h3{margin:16px 0 7px;font-size:12.5px;font-weight:600;color:var(--muted);
text-transform:uppercase;letter-spacing:.06em}
h2+h3{margin-top:4px}
.cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:0 28px}
.tw{overflow-x:auto;border:1px solid var(--line);border-radius:var(--r2)}
.tw.scroll{max-height:420px;overflow-y:auto}
table{border-collapse:collapse;width:100%;font:13px/1.35 var(--mono)}
th{position:sticky;top:0;background:var(--panel2);color:var(--muted);font-weight:500;
font-size:12px;text-align:left;padding:7px 12px;border-bottom:1px solid var(--line2);
white-space:nowrap}
td{padding:6px 12px;border-top:1px solid var(--line);white-space:nowrap;vertical-align:middle;
height:33px}
tbody tr:first-child td{border-top:0}
tbody tr:hover td{background:#19202a}
.n{text-align:right}
td.txt{white-space:normal;overflow-wrap:anywhere;min-width:28ch;max-width:72ch;
color:var(--muted)}
.dim{color:var(--faint)}
.pos{color:var(--good)}.neg{color:var(--bad)}
.b{display:inline-block;font:600 11.5px/1 var(--mono);letter-spacing:.03em;padding:3px 6px;
border-radius:4px;border:1px solid var(--line2);color:var(--muted);background:var(--panel2);
white-space:nowrap}
.b.good{color:var(--good);border-color:#2c5e45;background:#15271f}
.b.warn{color:var(--warn);border-color:#62512a;background:#2a2417}
.b.bad{color:var(--bad);border-color:#6d3633;background:#2d1a1a}
dl.kv{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:0;margin:0;
border:1px solid var(--line);border-radius:var(--r2);overflow:hidden}
dl.kv dt,dl.kv dd{padding:7px 12px;border-top:1px solid var(--line);margin:0}
dl.kv dt:first-of-type,dl.kv dd:first-of-type{border-top:0}
dl.kv dt{color:var(--muted);font-size:13.5px;background:var(--panel2)}
dl.kv dd{font:13.5px/1.45 var(--mono);overflow-wrap:anywhere}
dl.kv.row{grid-auto-flow:column;grid-template-columns:none;grid-template-rows:auto auto;
grid-auto-columns:minmax(0,1fr)}
dl.kv.row dt,dl.kv.row dd{border-top:0;border-left:1px solid var(--line)}
dl.kv.row dt:first-of-type,dl.kv.row dd:first-of-type{border-left:0}
dl.kv.row dt{font-size:12.5px;padding:8px 14px 2px}
dl.kv.row dd{font:600 17px/1.3 var(--mono);padding:2px 14px 10px;background:var(--panel2)}
.meter{margin:2px 0 16px}
.meter .lbl{display:flex;justify-content:space-between;gap:12px;font-size:13.5px;
color:var(--muted);margin-bottom:7px}
.meter .lbl b{font:600 13.5px var(--mono);color:var(--text)}
.bar{height:8px;border-radius:4px;background:var(--panel2);border:1px solid var(--line2);
overflow:hidden}
.bar i{display:block;height:100%;background:var(--good)}
.bar.warn i{background:var(--warn)}.bar.bad i{background:var(--bad)}
.tile .bar{height:5px;margin-top:9px}
.reasons{list-style:none;margin:0;padding:10px 12px;display:grid;gap:7px;
border:1px solid var(--line);border-radius:var(--r2)}
.reasons li{display:grid;grid-template-columns:minmax(0,1fr) 5ch 38%;align-items:center;
gap:10px;font:13px var(--mono)}
.reasons .n{color:var(--text)}
.reasons .bar{height:6px}
.reasons .bar i{background:var(--accent)}
details{margin-top:14px;border:1px solid var(--line);border-radius:var(--r2)}
summary{cursor:pointer;padding:9px 12px;color:var(--muted);font-size:13.5px;
list-style-position:inside}
summary:hover{color:var(--text)}
summary:focus-visible{outline:2px solid var(--accent);outline-offset:-2px}
details[open] summary{border-bottom:1px solid var(--line)}
details .tw{border:0;border-radius:0;max-height:440px;overflow-y:auto}
.empty{margin:0;padding:10px 12px;color:var(--faint);font-size:13.5px;
border:1px dashed var(--line2);border-radius:var(--r2)}
.err{margin:0;padding:10px 12px;color:var(--bad);font:13.5px var(--mono);
border:1px solid #6d3633;background:#2d1a1a;border-radius:var(--r2)}
.muted{color:var(--muted)}
ul.days{list-style:none;padding:0;margin:0;display:grid;gap:8px;max-width:420px}
ul.days a{display:block;padding:11px 14px;background:var(--panel);border:1px solid var(--line);
border-radius:var(--r);text-decoration:none;color:var(--text);font-family:var(--mono)}
ul.days a:hover{border-color:var(--accent)}
@media (max-width:1100px){.tiles{grid-template-columns:repeat(4,minmax(0,1fr))}
.grid>.stack{grid-column:span 12}}
@media (max-width:640px){.wrap{padding:0 14px}.tiles{grid-template-columns:repeat(2,1fr)}
nav{display:none}}
"""

# Columns whose values are states; shown as labelled badges coloured by meaning.
BADGE_COLS = {"status", "state", "broker_status", "outcome", "severity", "session_type", "type"}
# Long free text: allowed to wrap instead of widening the table.
WRAP_COLS = {"payload", "notes", "note", "reasons"}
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


def _is_num(value: Any) -> bool:
    return isinstance(value, int | float | Decimal) and not isinstance(value, bool)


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
    if not _is_num(value):
        return escape(fmt(value))
    text = escape(fmt(value))
    if value > 0:
        return f'<span class="pos">+{text}</span>'
    if value < 0:
        return f'<span class="neg">{text}</span>'
    return f'<span class="dim">{text}</span>'


def cell(col: str, value: Any) -> str:
    """The inner HTML of one table cell, escaped."""
    if value is None:
        return '<span class="dim">-</span>'
    if col in BADGE_COLS:
        return badge(value)
    if "pnl" in col or "p&l" in col.lower() or col.endswith("_loss"):
        return signed(value)
    return escape(fmt(value))


def table(rows: list[dict[str, Any]], empty: str = "none", *, scroll: bool = False) -> str:
    if not rows:
        return f'<p class="empty muted">{escape(empty)}</p>'
    cols = list(rows[0])
    numeric = {c for c in cols if any(_is_num(r.get(c)) for r in rows)}

    def cls(c: str) -> str:
        if c in numeric:
            return ' class="n"'
        return ' class="txt"' if c in WRAP_COLS else ""

    head = "".join(f"<th{cls(c) if c in numeric else ''}>{escape(c)}</th>" for c in cols)
    body = "".join(
        "<tr>" + "".join(f"<td{cls(c)}>{cell(c, r.get(c))}</td>" for c in cols) + "</tr>"
        for r in rows
    )
    wrap = "tw scroll" if scroll else "tw"
    return (
        f'<div class="{wrap}"><table><thead><tr>{head}</tr></thead>'
        f"<tbody>{body}</tbody></table></div>"
    )


def kv(pairs: dict[str, Any], *, row: bool = False) -> str:
    """Key-value pairs as a definition list: two columns, or one row of stats."""
    items = "".join(
        f"<dt>{escape(str(k))}</dt><dd>{cell(str(k), v)}</dd>" for k, v in pairs.items()
    )
    return f'<dl class="{"kv row" if row else "kv"}">{items}</dl>'


def _pct(part: Any, whole: Any) -> float | None:
    if not (_is_num(part) and _is_num(whole)) or whole <= 0:
        return None
    return max(0.0, min(100.0, float(part) / float(whole) * 100))


def meter_bar(pct: float | None, warn_at: float = 50, bad_at: float = 80) -> str:
    if pct is None:
        return ""
    level = "bad" if pct >= bad_at else "warn" if pct >= warn_at else ""
    return f'<div class="bar {level}"><i style="width:{pct:.1f}%"></i></div>'


def _h3(text: str) -> str:
    return f"<h3>{escape(text)}</h3>"


def _status(s: Section) -> str:
    return (
        _h3("Calendar")
        + table(s["calendar"], "no calendar row for this day")
        + _h3("Runs")
        + table(s["runs"], "no run started")
        + _h3("Session events")
        + table(s["session_events"], "none yet")
    )


def _kite(s: Section) -> str:
    return kv({k: v for k, v in s.items()})


def _pnl(s: Section) -> str:
    pct = _pct(s["venture_used"], s["venture_stop"])
    used = f"{pct:.1f}% used" if pct is not None else ""
    meter = (
        '<div class="meter"><div class="lbl"><span>Venture stop</span>'
        f"<span><b>{escape(fmt(s['venture_used']))}</b> of {escape(fmt(s['venture_stop']))}"
        f" &middot; {used}</span></div>{meter_bar(pct)}</div>"
    )
    summary = kv(
        {
            "net P&L, all days (estimated)": s["net_total"],
            "running costs": s["running_costs"],
            "venture stop used": s["venture_used"],
            "venture stop limit": s["venture_stop"],
            "headroom": s["venture_headroom"],
        },
        row=True,
    )
    return (
        summary
        + f'<div style="margin-top:16px">{meter}</div>'
        + _h3("Daily ledger")
        + table(s["ledger"], "no ledger rows yet")
    )


def _reasons(reasons: Any) -> str:
    if not isinstance(reasons, dict) or not reasons:
        return ""
    nums = [v for v in reasons.values() if _is_num(v)]
    top = max(nums) if nums else 0
    rows = sorted(reasons.items(), key=lambda kv_: -kv_[1] if _is_num(kv_[1]) else 0)
    items = "".join(
        f'<li><span>{escape(str(k))}</span><span class="n">{escape(fmt(v))}</span>'
        f"{meter_bar(_pct(v, top), 101, 101)}</li>"
        for k, v in rows
    )
    return f'<ul class="reasons" aria-label="exclusion reasons">{items}</ul>'


def _universe(s: Section) -> str:
    latest = s["latest"]
    head = (
        '<p class="empty muted">no universe recorded for this day</p>'
        if latest is None
        else kv(
            {
                "built at": latest["occurred_at"],
                "mode": latest["mode"],
                "members": latest["members"],
                "excluded": latest["excluded"],
            },
            row=True,
        )
        + _h3("Exclusion reasons")
        + (_reasons(latest["reasons"]) or kv({"exclusion reasons": latest["reasons"]}))
    )
    members = s["members"]
    if not members:
        return head + table(members, "no members")
    return (
        head
        + f"<details><summary>Members ({len(members)} shown)</summary>"
        + table(members)
        + "</details>"
    )


def _positions_orders(s: Section) -> str:
    return (
        _h3("Positions")
        + table(s["positions"], "no positions")
        + _h3("Orders")
        + table(s["orders"], "no orders")
    )


def _incidents(s: Section) -> str:
    return (
        '<div class="cols"><div>'
        + _h3("Alerts by severity and status")
        + table(s["alerts"], "no alerts")
        + "</div><div>"
        + _h3("Reconciliations")
        + table(s["reconciliations"], "none")
        + "</div></div>"
        + _h3("Events")
        + table(s["events"], "no events", scroll=True)
    )


def _data(s: Section) -> str:
    return (
        _h3("Candles stored for the day")
        + table(s["candles"], "no bars stored for this day")
        + _h3("Compliance evidence covered to")
        + table(s["compliance_coverage"], "none loaded")
    )


def _disk(s: Section) -> str:
    bars = "".join(
        f'<div class="meter"><div class="lbl"><span>{escape(str(v.get("path")))}</span>'
        f"<span><b>{escape(fmt(v.get('used_pct')))}%</b> used</span></div>"
        f"{meter_bar(v.get('used_pct'), 75, 90)}</div>"
        for v in s["volumes"]
        if _is_num(v.get("used_pct"))
    )
    return bars + table(s["volumes"], "no path configured")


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


# Summary strip: each tile restates a value from its section, or says it is unavailable.


def _tile(
    label: str,
    value: str,
    sub: str = "",
    *,
    extra: str = "",
    wide: bool = False,
    alarm: bool = False,
) -> str:
    cls = "tile" + (" w2" if wide else "") + (" alarm" if alarm else "")
    sub_html = f'<div class="s">{sub}</div>' if sub else ""
    return (
        f'<div class="{cls}"><div class="k">{escape(label)}</div>'
        f'<div class="v">{value}</div>{sub_html}{extra}</div>'
    )


def _short(value: Any, pattern: str = "%d %b %H:%M") -> str:
    """A timestamp as 'DD Mon HH:MM' for the summary strip; other values as fmt gives them."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return str(value)
    if isinstance(value, datetime):
        return value.astimezone(IST).strftime(pattern)
    return fmt(value)


def _ok(s: Section | None) -> bool:
    return isinstance(s, dict) and "error" not in s


def _tiles(sections: dict[str, Section]) -> str:
    na = '<span class="dim">n/a</span>'
    out: list[str] = []

    st = sections.get("status")
    if _ok(st) and st and st.get("runs"):
        run = st["runs"][0]
        since = escape(_short(run.get("started_at"), "%H:%M"))
        sub = f"{escape(fmt(run.get('mode')))} &middot; since {since}"
        alarm = tone(run.get("status")) == "bad"
        out.append(_tile("Engine run", badge(run.get("status")), sub, alarm=alarm))
    else:
        out.append(_tile("Engine run", na if not _ok(st) else badge("no run"), ""))

    kite = sections.get("kite_login")
    if _ok(kite) and kite:
        sub = f"expires {escape(_short(kite.get('expires_at')))}" if kite.get("expires_at") else ""
        alarm = str(kite.get("state")) != "valid"
        out.append(_tile("Kite login", badge(kite.get("state")), sub, alarm=alarm))
    else:
        out.append(_tile("Kite login", na))

    pnl = sections.get("pnl")
    if _ok(pnl) and pnl:
        costs = escape(fmt(pnl.get("running_costs")))
        out.append(
            _tile("Net P&L, all days (est.)", signed(pnl.get("net_total")), f"costs {costs}")
        )
        pct = _pct(pnl.get("venture_used"), pnl.get("venture_stop"))
        sub = f"of {escape(fmt(pnl.get('venture_stop')))} stop"
        if pct is not None:
            sub += f" &middot; {pct:.1f}% used"
        head = escape(fmt(pnl.get("venture_headroom")))
        out.append(_tile("Venture stop headroom", head, sub, extra=meter_bar(pct), wide=True))
    else:
        out.append(_tile("Net P&L, all days (est.)", na))
        out.append(_tile("Venture stop headroom", na, wide=True))

    uni = sections.get("universe")
    latest = uni.get("latest") if _ok(uni) and uni else None
    if latest:
        sub = f"{escape(fmt(latest.get('excluded')))} excluded"
        out.append(_tile("Universe", escape(fmt(latest.get("members"))), sub))
    else:
        out.append(_tile("Universe", na if not _ok(uni) else '<span class="dim">none</span>'))

    po = sections.get("positions_orders")
    if _ok(po) and po:
        pos = po.get("positions") or []
        n_open = sum(1 for p in pos if str(p.get("state", "")).upper() == "OPEN")
        sub = f"{len(pos)} today &middot; {len(po.get('orders') or [])} orders"
        out.append(_tile("Open positions", str(n_open), sub))
    else:
        out.append(_tile("Open positions", na))

    disk = sections.get("disk")
    vols = disk.get("volumes") if _ok(disk) and disk else None
    if vols and "free_gb" in vols[0]:
        v = vols[0]
        sub = f"{escape(str(v.get('path')))} &middot; {escape(fmt(v.get('used_pct')))}% used"
        out.append(_tile("Disk free", f"{escape(fmt(v['free_gb']))} GB", sub))
    else:
        out.append(_tile("Disk free", na))
    return f'<section class="tiles" aria-label="Summary">{"".join(out)}</section>'


MARK = (
    '<svg width="20" height="20" viewBox="0 0 20 20" aria-hidden="true">'
    '<rect x="1" y="1" width="18" height="18" rx="5" fill="none" stroke="#6cc6d9" '
    'stroke-width="1.5"/><path d="M5 13l3.2-3.6 2.6 2.4L15 7" fill="none" stroke="#6cc6d9" '
    'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>'
)


def page(day: date, now: datetime, sections: dict[str, Section], *, static: bool = False) -> str:
    nav = "".join(f'<a href="#{k}">{escape(label)}</a>' for k, label in NAV)
    daynav = (
        ""
        if static
        else '<nav class="daynav" aria-label="Day">'
        f'<a href="/?day={day - timedelta(days=1):%Y-%m-%d}">&larr; Previous day</a>'
        f'<a href="/?day={day + timedelta(days=1):%Y-%m-%d}">Next day &rarr;</a></nav>'
    )
    parts = [
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>AlgoT {day}</title><style>{CSS}</style><body>",
        f'<header class="top"><div class="wrap"><div class="brand">{MARK}AlgoT'
        f'<small>dashboard</small></div><nav aria-label="Sections">{nav}</nav>'
        f'<div class="ro"><span class="dot"></span>Read only</div></div></header>',
        '<main class="wrap"><div class="head"><div>',
        f"<h1>{day:%a %d %b %Y} <span>&middot; daily operations</span></h1>",
        f'<p class="note">Read only. Generated {escape(fmt(now))} IST. '
        + ("Static snapshot: shows the database as it was when generated. " if static else "")
        + "Control stays in Telegram and the CLI.</p>",
        f"</div>{daynav}</div>",
        _tiles(sections),
        '<div class="grid">',
    ]
    for names, span in LAYOUT:
        parts.append(f'<div class="stack {span}">')
        for name in names:
            section = sections[name]
            parts.append(f'<section class="card" id="{name}"><h2>{escape(TITLES[name])}</h2>')
            if "error" in section:
                parts.append(f'<p class="err">unavailable ({escape(str(section["error"]))})</p>')
            else:
                parts.append(RENDER[name](section))
            parts.append("</section>")
        parts.append("</div>")
    parts.append("</div></main></body></html>")
    return "".join(parts)
