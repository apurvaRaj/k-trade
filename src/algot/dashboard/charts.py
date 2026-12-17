"""Server-rendered charts: positioned HTML and CSS, no chart library and no JavaScript.

Every chart is computed from values already in the sections, and every figure it shows is
also in a table on the page. Positions and sizes are numbers computed here; text is escaped.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time
from decimal import Decimal
from html import escape
from typing import Any

from algot.clock import IST
from algot.dashboard.ui import as_dt, fmt, is_num, pct, tone

Section = dict[str, Any]
DEFAULT_OPEN, DEFAULT_CLOSE = time(9, 15), time(15, 30)
AXIS_START, AXIS_END = 8 * 60 + 30, 15 * 60 + 45  # minutes after midnight IST


def _minutes(value: Any) -> float | None:
    dt = as_dt(value)
    if dt is None or dt.tzinfo is None:
        return None
    local = dt.astimezone(IST)
    return local.hour * 60 + local.minute + local.second / 60


def _x(minute: float, lo: float, hi: float) -> float:
    return max(0.0, min(100.0, (minute - lo) / (hi - lo) * 100))


def _on_day(value: Any, day: date) -> bool:
    dt = as_dt(value)
    return bool(dt and dt.tzinfo and dt.astimezone(IST).date() == day)


def _t(value: Any) -> str:
    dt = as_dt(value)
    return dt.astimezone(IST).strftime("%H:%M:%S") if dt and dt.tzinfo else fmt(value)


# Session timeline -----------------------------------------------------------------------------


def _hours(cal: dict[str, Any] | None) -> tuple[time, time, bool]:
    if cal and isinstance(cal.get("open_time"), time) and isinstance(cal.get("close_time"), time):
        return cal["open_time"], cal["close_time"], True
    return DEFAULT_OPEN, DEFAULT_CLOSE, False


def _mark(x: float, kind: str, title: str, text: str = "") -> str:
    label = f'<span class="ml">{escape(text)}</span>' if text else ""
    return (
        f'<span class="mk {kind}" style="left:{x:.2f}%" tabindex="0">'
        f'<span class="sr">{escape(title)}</span>'
        f'<span class="tip" aria-hidden="true">{escape(title)}</span>{label}</span>'
    )


def timeline(sections: dict[str, Section], day: date, now: datetime) -> str:
    """The trading day on one axis: market hours, runs, universe, positions, orders, events."""
    st = sections.get("status")
    st = st if isinstance(st, dict) and "error" not in st else {}
    cal_rows = st.get("calendar") or []
    open_t, close_t, known = _hours(cal_rows[0] if cal_rows else None)
    lo = min(AXIS_START, open_t.hour * 60 + open_t.minute - 45)
    hi = max(AXIS_END, close_t.hour * 60 + close_t.minute + 15)

    def x(minute: float) -> float:
        return _x(minute, lo, hi)

    o = x(open_t.hour * 60 + open_t.minute)
    c = x(close_t.hour * 60 + close_t.minute)
    hours_label = f"{open_t:%H:%M} to {close_t:%H:%M}" + ("" if known else " (default hours)")
    now_m = _minutes(now) if now.astimezone(IST).date() == day else None
    ticks = "".join(
        f'<span class="tk" style="left:{x(h * 60):.2f}%">{h:02d}:00</span>'
        for h in range(lo // 60 + 1, hi // 60 + 1)
        if h * 60 <= hi and (now_m is None or not -50 < now_m - h * 60 < 25)
    )

    system: list[str] = []
    for run in st.get("runs") or []:
        for key, word in (("started_at", "Engine run started"), ("ended_at", "Engine run ended")):
            m = _minutes(run.get(key))
            if m is not None and _on_day(run.get(key), day):
                title = (
                    f"{word} {_t(run.get(key))} ({fmt(run.get('mode'))}, {fmt(run.get('status'))})"
                )
                system.append(_mark(x(m), "run" if key == "started_at" else "run end", title))
    for ev in st.get("session_events") or []:
        m = _minutes(ev.get("occurred_at"))
        if m is not None:
            system.append(_mark(x(m), "sess", f"{fmt(ev.get('type'))} {_t(ev.get('occurred_at'))}"))
    kite = sections.get("kite_login")
    if isinstance(kite, dict) and _on_day(kite.get("occurred_at"), day):
        m = _minutes(kite.get("occurred_at"))
        if m is not None:
            system.append(_mark(x(m), "kite", f"Kite login {_t(kite.get('occurred_at'))}"))
    uni = sections.get("universe")
    latest = uni.get("latest") if isinstance(uni, dict) and "error" not in uni else None
    if latest and _on_day(latest.get("occurred_at"), day):
        m = _minutes(latest.get("occurred_at"))
        if m is not None:
            title = f"Universe built {_t(latest.get('occurred_at'))}: {fmt(latest.get('members'))}"
            system.append(_mark(x(m), "uni", title + " members"))

    po = sections.get("positions_orders")
    po = po if isinstance(po, dict) and "error" not in po else {}
    end_m = _minutes(now) if now.astimezone(IST).date() == day else hi
    spans: list[str] = []
    ends: list[float] = []  # right edge of the last span in each row, to pack rows
    for p in sorted(po.get("positions") or [], key=lambda p: _minutes(p.get("opened_at")) or 0):
        a = _minutes(p.get("opened_at"))
        if a is None:
            continue
        b = _minutes(p.get("closed_at")) if p.get("closed_at") else end_m
        b = a if b is None else max(a, b)
        pnl = p.get("net_pnl")
        sign = "up" if is_num(pnl) and pnl > 0 else "down" if is_num(pnl) and pnl < 0 else ""
        sym = fmt(p.get("symbol"))
        title = (
            f"{sym} {fmt(p.get('side'))} {fmt(p.get('state'))}: {_t(p.get('opened_at'))} to "
            f"{_t(p.get('closed_at')) if p.get('closed_at') else 'now'}, net P&L {fmt(pnl)}"
        )
        left, width = x(a), max(0.6, x(b) - x(a))
        row = next((i for i, end in enumerate(ends) if end + 1 < left), len(ends))
        ends[row : row + 1] = [left + max(width, 8)]
        spans.append(
            f'<div class="span {sign}" style="--row:{row};left:{left:.2f}%;'
            f'width:{width:.2f}%" '
            f'tabindex="0"><span class="sr">{escape(title)}</span>'
            f'<span class="tip" aria-hidden="true">{escape(title)}</span>'
            f'<b aria-hidden="true">{escape(sym)}</b></div>'
        )
    orders = []
    for od in po.get("orders") or []:
        m = _minutes(od.get("created_at"))
        if m is None:
            continue
        side = "buy" if str(od.get("side", "")).upper() == "BUY" else "sell"
        title = (
            f"{fmt(od.get('leg'))} {fmt(od.get('side'))} {fmt(od.get('symbol'))} "
            f"{fmt(od.get('filled_qty'))}/{fmt(od.get('qty'))} @ {fmt(od.get('limit_price'))}, "
            f"{fmt(od.get('broker_status'))}, {_t(od.get('created_at'))}"
        )
        orders.append(_mark(x(m), f"ord {side}", title))

    inc = sections.get("incidents")
    inc = inc if isinstance(inc, dict) and "error" not in inc else {}
    events = []
    for ev in inc.get("events") or []:
        m = _minutes(ev.get("occurred_at"))
        if m is not None:
            title = f"{fmt(ev.get('type'))} {_t(ev.get('occurred_at'))}"
            events.append(_mark(x(m), f"ev {tone(ev.get('type'))}", title))
    for rc in inc.get("reconciliations") or []:
        m = _minutes(rc.get("started_at"))
        if m is not None:
            title = f"Reconciliation {fmt(rc.get('trigger'))} {fmt(rc.get('outcome'))}"
            events.append(
                _mark(x(m), f"rec {tone(rc.get('outcome'))}", f"{title} {_t(rc.get('started_at'))}")
            )

    now_line = ""
    if now.astimezone(IST).date() == day:
        nm = _minutes(now)
        if nm is not None and lo <= nm <= hi:
            now_line = (
                f'<div class="now" style="left:{x(nm):.2f}%"><span>now {_t(now)[:5]}</span></div>'
            )

    def lane(name: str, body: str, empty: str, cls: str = "") -> str:
        inner = body or f'<span class="lane-empty">{escape(empty)}</span>'
        return (
            f'<div class="lane {cls}"><div class="ln">{escape(name)}</div>'
            f'<div class="lt">{inner}</div></div>'
        )

    rows = max(1, len(ends))
    pos_body = "".join(spans)
    return (
        f'<div class="tl" role="group" aria-label="Session timeline, market hours {hours_label}">'
        f'<div class="tl-in"><div class="lane axis"><div class="ln"></div><div class="lt">'
        f'<div class="mkt" style="left:{o:.2f}%;width:{c - o:.2f}%" '
        f'title="Market hours {escape(hours_label)}"></div>{ticks}</div></div>'
        + lane("System", "".join(system), "no runs or logins")
        + f'<div class="lane pos" style="--rows:{rows}"><div class="ln">Positions</div>'
        f'<div class="lt">{pos_body or "<span class=lane-empty>no positions</span>"}</div></div>'
        + lane("Orders", "".join(orders), "no orders")
        + lane("Events", "".join(events), "no events")
        + f'<div class="tl-over"><div class="tl-hours" style="left:{o:.2f}%;width:{c - o:.2f}%">'
        f"</div>{now_line}</div></div></div>"
        + '<ul class="legend" aria-label="Timeline key">'
        + "".join(
            f'<li><i class="key {k}" aria-hidden="true"></i>{t}</li>'
            for k, t in (
                ("k-mkt", "Market hours"),
                ("k-run", "Engine run"),
                ("k-login", "Kite login"),
                ("k-sess", "Session event"),
                ("k-uni", "Universe built"),
                ("k-up", "Position, net P&amp;L up"),
                ("k-down", "Position, net P&amp;L down"),
                ("k-buy", "Buy order"),
                ("k-sell", "Sell order"),
                ("k-ev", "Event"),
                ("k-warn", "Warning event"),
                ("k-rec", "Reconciliation"),
            )
        )
        + "</ul>"
    )


# Venture-stop runway --------------------------------------------------------------------------


def runway(s: Section) -> str:
    used = pct(s.get("venture_used"), s.get("venture_stop"))
    lvl = "bad" if used is not None and used >= 80 else "warn" if used and used >= 50 else "good"
    fill = f'<i class="fill {lvl}" style="width:{used:.2f}%"></i>' if used is not None else ""
    marks = "".join(
        f'<span class="th" style="left:{p}%" title="{p}% of the stop"></span>' for p in (50, 80)
    )
    label = (
        f"Venture stop {used:.1f}% used: {fmt(s.get('venture_used'))} of "
        f"{fmt(s.get('venture_stop'))}"
        if used is not None
        else "Venture stop usage unknown"
    )
    return (
        f'<div class="runway" role="img" aria-label="{escape(label)}">{fill}{marks}</div>'
        '<div class="runway-axis" aria-hidden="true"><span>0</span><span>50%</span>'
        "<span>80%</span><span>stop</span></div>"
    )


# P&L by day -----------------------------------------------------------------------------------


def pnl_bars(ledger: list[dict[str, Any]], day: date | None = None) -> str:
    """Net estimated P&L per trade date (summed over run modes), oldest on the left."""
    by_day: dict[Any, Decimal] = defaultdict(Decimal)
    for r in ledger:
        v = r.get("net_pnl_est")
        if is_num(v) and r.get("trade_date") is not None:
            by_day[r["trade_date"]] += Decimal(str(v))
    if not by_day:
        return '<p class="empty">no net P&amp;L in the ledger yet</p>'
    days = sorted(by_day)
    top_up = max(max(by_day.values()), Decimal(0))
    top_down = max(-min(by_day.values()), Decimal(0))
    span = (top_up + top_down) or Decimal(1)
    zero = float(top_up / span) * 100  # distance of the zero line from the top, in %
    bars = []
    for d in days:
        v = by_day[d]
        h = max(float(abs(v) / span) * 100, 0.8)
        sign = "up" if v > 0 else "down" if v < 0 else "flat"
        place = f"bottom:{100 - zero:.2f}%" if v > 0 else f"top:{zero:.2f}%"
        day_text = d.strftime("%a %d %b") if isinstance(d, date) else fmt(d)
        tick = d.strftime("%d") if isinstance(d, date) else fmt(d)
        now = " cur" if d == day else ""
        title = f"{day_text}{' (this day)' if now else ''}: net {'+' if v > 0 else ''}{fmt(v)}"
        bars.append(
            f'<li class="{sign}{now}" tabindex="0"><span class="sr">{escape(title)}</span>'
            f'<span class="tip" aria-hidden="true">{escape(title)}</span>'
            f'<span class="pc"><i style="{place};height:{h:.2f}%"></i></span>'
            f'<span class="d">{escape(tick)}</span></li>'
        )
    best = max(days, key=lambda d: by_day[d])
    worst = min(days, key=lambda d: by_day[d])
    total = sum(by_day.values(), Decimal(0))

    def stat(k: str, v: Decimal, when: Any = None) -> str:
        cls = "pos" if v > 0 else "neg" if v < 0 else "dim"
        txt = ("+" if v > 0 else "") + fmt(v)
        tail = ""
        if when is not None:
            when_text = when.strftime("%d %b") if isinstance(when, date) else fmt(when)
            tail = f" <small>{escape(when_text)}</small>"
        value = f'<span class="{cls}">{escape(txt)}</span>{tail}'
        return f"<div><dt>{escape(k)}</dt><dd>{value}</dd></div>"

    scale = (
        f'<span style="top:0">+{escape(fmt(top_up))}</span>'
        f'<span style="top:{zero:.2f}%">0</span>'
        f'<span style="top:100%">-{escape(fmt(top_down))}</span>'
    )
    return (
        f'<dl class="pstats">{stat(f"Sum of the {len(days)} days shown", total)}'
        f"{stat('Best day', by_day[best], best)}{stat('Worst day', by_day[worst], worst)}</dl>"
        f'<div class="pchart" style="--z:{zero:.2f}%"><div class="scale" aria-hidden="true">'
        f'{scale}</div><ol class="pbars" aria-label="Net estimated P&amp;L by day, '
        f'{len(days)} days, oldest first">{"".join(bars)}</ol></div>'
    )


# Universe -------------------------------------------------------------------------------------


def reasons(data: Any) -> str:
    if not isinstance(data, dict) or not data:
        return ""
    nums = [v for v in data.values() if is_num(v)]
    top = max(nums) if nums else 0
    rows = sorted(data.items(), key=lambda kv: -kv[1] if is_num(kv[1]) else 0)
    items = "".join(
        f'<li><span class="rk">{escape(str(k).replace("_", " "))}</span>'
        f'<span class="rv">{escape(fmt(v))}</span>'
        f'<span class="rb"><i style="width:{pct(v, top) or 0:.1f}%"></i></span></li>'
        for k, v in rows
    )
    return f'<ul class="reasons" aria-label="Exclusion reasons, by count">{items}</ul>'


def split(members: Any, excluded: Any) -> str:
    """Members against exclusions as one proportional bar, with both numbers as text."""
    try:
        m, e = int(members), int(excluded)
    except (TypeError, ValueError):
        return ""
    total = m + e
    if total <= 0:
        return ""
    share = m / total * 100
    return (
        f'<div class="split" role="img" aria-label="{m} members, {e} excluded of {total}">'
        f'<i style="width:{share:.2f}%"></i></div>'
        f'<div class="split-k"><span><i class="lg in"></i>{m} in</span>'
        f'<span>{e} excluded<i class="lg out"></i></span></div>'
    )


def fill(row: dict[str, Any]) -> str:
    """Filled quantity of an order as text plus a small bar (orders table)."""
    q, f = row.get("filled_qty"), row.get("qty")
    share = pct(q, f)
    text = escape(fmt(q))
    if share is None:
        return text
    done = " done" if share >= 100 else ""
    return (
        f'<span class="fillq">{text}<span class="mini{done}" aria-hidden="true">'
        f'<i style="width:{share:.0f}%"></i></span></span>'
    )


# Stock charts ---------------------------------------------------------------------------------

CHART_W, CHART_H = 720, 230
PAD_L, PAD_R, PAD_T, PAD_B = 8, 56, 10, 22

Bar = tuple[dict[str, Any], float]  # a stored one-minute bar and its minute after midnight IST


def _num(value: Any) -> float | None:
    return float(value) if is_num(value) else None


def _bars(item: dict[str, Any]) -> list[Bar]:
    out: list[Bar] = []
    for b in item.get("bars") or []:
        m = _minutes(b.get("ts"))
        if m is not None and all(
            _num(b.get(k)) is not None for k in ("open", "high", "low", "close")
        ):
            out.append((b, m))
    return out


def _fills(item: dict[str, Any]) -> list[Bar]:
    out: list[Bar] = []
    for f in item.get("fills") or []:
        m = _minutes(f.get("ts"))
        if m is not None and _num(f.get("price")) is not None:
            out.append((f, m))
    return out


def stock_chart(item: dict[str, Any], day: date) -> str:
    """Candlesticks, VWAP, fills and the working stop for one stock, as one inline SVG.

    Computed from rows the section already carries (every figure is also in the facts row under
    the chart and in the positions and orders tables). Text is escaped; numbers are formatted
    here.
    """
    bars, fills = _bars(item), _fills(item)
    if not bars:
        return '<p class="empty">No one-minute bars stored for this stock yet.</p>'
    lo_m = min([m for _, m in bars] + [m for _, m in fills])
    hi_m = max([m + 1 for _, m in bars] + [m + 1 for _, m in fills])
    lines: list[tuple[float, str, str]] = []  # price, css class, label
    for p in item.get("positions") or []:
        a = _num(p.get("avg_entry"))
        if a is not None:
            lines.append((a, "ln-entry", "entry"))
    for w in item.get("working") or []:
        price = _num(w.get("limit_price"))
        if price is not None:
            lines.append((price, "ln-stop", str(w.get("leg", "")).lower()))
    prices = [float(b[k]) for b, _ in bars for k in ("high", "low")]
    prices += [float(f["price"]) for f, _ in fills]
    prices += [p for p, _, _ in lines]
    p_lo, p_hi = min(prices), max(prices)
    if p_hi - p_lo < 1e-9:
        p_lo, p_hi = p_lo - 0.5, p_hi + 0.5
    pad = (p_hi - p_lo) * 0.06
    p_lo, p_hi = p_lo - pad, p_hi + pad
    plot_w = CHART_W - PAD_L - PAD_R
    plot_h = CHART_H - PAD_T - PAD_B

    def x(minute: float) -> float:
        return PAD_L + (minute - lo_m) / max(hi_m - lo_m, 1) * plot_w

    def y(price: float) -> float:
        return PAD_T + (p_hi - price) / (p_hi - p_lo) * plot_h

    right = PAD_L + plot_w
    body_w = max(1.0, min(plot_w / max(hi_m - lo_m, 1) * 0.7, 9.0))
    out: list[str] = []
    for i in range(5):  # price grid and labels
        price = p_lo + (p_hi - p_lo) * i / 4
        yy = y(price)
        out.append(f'<line class="grid" x1="{PAD_L}" x2="{right}" y1="{yy:.1f}" y2="{yy:.1f}"/>')
        out.append(f'<text class="ax" x="{right + 4}" y="{yy + 3:.1f}">{price:,.2f}</text>')
    hour = int(lo_m // 60) + 1
    while hour * 60 < hi_m:
        xx = x(hour * 60)
        out.append(
            f'<line class="grid" x1="{xx:.1f}" x2="{xx:.1f}" y1="{PAD_T}" y2="{PAD_T + plot_h}"/>'
        )
        out.append(
            f'<text class="ax" x="{xx:.1f}" y="{CHART_H - 6}" '
            f'text-anchor="middle">{hour:02d}:00</text>'
        )
        hour += 1
    for price, cls, name in lines:
        yy = y(price)
        out.append(f'<line class="{cls}" x1="{PAD_L}" x2="{right}" y1="{yy:.1f}" y2="{yy:.1f}"/>')
        out.append(
            f'<text class="ax" x="{PAD_L + 2}" y="{yy - 3:.1f}">{escape(name)} {price:,.2f}</text>'
        )
    vp = vv = 0.0  # running VWAP from the typical price
    vwap: list[str] = []
    for b, m in bars:
        o, h, lo, c = (float(b[k]) for k in ("open", "high", "low", "close"))
        xx = x(m + 0.5)
        top, bot = y(max(o, c)), y(min(o, c))
        out.append(
            f'<g class="{"cu" if c >= o else "cd"}">'
            f'<line x1="{xx:.1f}" x2="{xx:.1f}" y1="{y(h):.1f}" y2="{y(lo):.1f}"/>'
            f'<rect x="{xx - body_w / 2:.1f}" y="{top:.1f}" width="{body_w:.1f}" '
            f'height="{max(bot - top, 1):.1f}"/></g>'
        )
        vol = float(b["volume"]) if is_num(b.get("volume")) else 0.0
        if vol > 0:
            vp += (h + lo + c) / 3 * vol
            vv += vol
        if vv > 0:
            vwap.append(f"{xx:.1f},{y(vp / vv):.1f}")
    if len(vwap) > 1:
        out.append(f'<polyline class="vwap" points="{" ".join(vwap)}"/>')
    for f, m in fills:
        qty: Any = f.get("signed_qty")
        buy = bool(is_num(qty) and qty > 0)
        xx, yy = x(m + 0.5), y(float(f["price"]))
        pts = (
            f"{xx:.1f},{yy - 1:.1f} {xx - 5:.1f},{yy + 9:.1f} {xx + 5:.1f},{yy + 9:.1f}"
            if buy
            else f"{xx:.1f},{yy + 1:.1f} {xx - 5:.1f},{yy - 9:.1f} {xx + 5:.1f},{yy - 9:.1f}"
        )
        shown = abs(qty) if is_num(qty) else qty
        title = (
            f"{'Buy' if buy else 'Sell'} {fmt(shown)} at {fmt(f['price'])}, "
            f"{_t(f.get('ts'))} ({fmt(f.get('leg'))})"
        )
        out.append(
            f'<polygon class="fill {"fb" if buy else "fs"}" points="{pts}">'
            f"<title>{escape(title)}</title></polygon>"
        )
    first, last = bars[0][0], bars[-1][0]
    label = (
        f"{item.get('symbol')}: {len(bars)} one-minute bars, open {fmt(first['open'])}, "
        f"last close {fmt(last['close'])}, {len(fills)} fills"
    )
    return (
        f'<svg class="sc" viewBox="0 0 {CHART_W} {CHART_H}" role="img" '
        f'aria-label="{escape(label)}" preserveAspectRatio="xMidYMid meet">'
        + "".join(out)
        + "</svg>"
    )


def bar_summary(item: dict[str, Any]) -> dict[str, Any]:
    """The numbers the chart shows, for the facts row under it."""
    bars = [b for b, _ in _bars(item)]
    if not bars:
        return {}
    return {
        "bars": len(bars),
        "open": bars[0]["open"],
        "high": max(Decimal(str(b["high"])) for b in bars),
        "low": min(Decimal(str(b["low"])) for b in bars),
        "last": bars[-1]["close"],
        "last_bar": bars[-1].get("ts"),
    }
