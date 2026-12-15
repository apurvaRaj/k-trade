"""The overview's checks: one line per question the operator asks first.

Each check restates values already in the sections and gives them a tone. Thresholds are visual
only (as in round one: venture stop amber at 50% used, red at 80%; disk amber at 75%, red at
90%); they are not system limits.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from algot.clock import IST
from algot.dashboard.ui import as_dt, fmt, is_num, level, pct, tone

Section = dict[str, Any]
FEED_LAG_WARN_MIN = 3


@dataclass(frozen=True)
class Check:
    key: str  # section anchor the check links to
    name: str
    tone: str  # 'good', 'warn', 'bad' or '' (informational)
    text: str  # plain text; escaped by the caller


def ok(s: Section | None) -> bool:
    return isinstance(s, dict) and "error" not in s


def _err(key: str, name: str, s: Section | None) -> Check:
    error = s.get("error") if isinstance(s, dict) else "missing"
    return Check(key, name, "bad", f"unavailable ({error})")


def _hm(value: Any) -> str:
    dt = as_dt(value)
    return dt.astimezone(IST).strftime("%H:%M") if dt and dt.tzinfo else fmt(value)


def engine(s: Section | None) -> Check:
    if not ok(s) or s is None:
        return _err("status", "Engine", s)
    runs = s.get("runs") or []
    if not runs:
        return Check("status", "Engine", "warn", "no run started")
    run = runs[0]
    status = fmt(run.get("status"))
    text = f"{status} · {fmt(run.get('mode'))} since {_hm(run.get('started_at'))}"
    if run.get("ended_at"):
        text = f"{status} · ended {_hm(run.get('ended_at'))}"
    return Check("status", "Engine", tone(status) or "", text)


def kite(s: Section | None, now: datetime) -> Check:
    if not ok(s) or s is None:
        return _err("kite_login", "Kite login", s)
    state = fmt(s.get("state"))
    expires = as_dt(s.get("expires_at"))
    text = state
    if expires and expires.tzinfo:
        text += f" · expires {expires.astimezone(IST):%d %b %H:%M}"
    t = "good" if state == "valid" else "bad" if tone(state) == "bad" else "warn"
    return Check("kite_login", "Kite login", t, text)


def feed(s: Section | None, day: date, now: datetime) -> Check:
    if not ok(s) or s is None:
        return _err("data_health", "Market feed", s)
    candles = s.get("candles") or []
    if not candles:
        return Check("data_health", "Market feed", "warn", "no bars stored for this day")
    lasts = [d for d in (as_dt(c.get("last_bar")) for c in candles) if d and d.tzinfo]
    symbols = max((c.get("symbols") for c in candles if is_num(c.get("symbols"))), default=None)
    text = f"{fmt(symbols)} symbols" if symbols is not None else "bars stored"
    if not lasts:
        return Check("data_health", "Market feed", "", text)
    last = max(lasts)
    text += f" · last bar {last.astimezone(IST):%H:%M}"
    lag = (now - last).total_seconds() / 60
    live = now.astimezone(IST).date() == day and 9 * 60 + 16 <= _minute(now) <= 15 * 60 + 30
    if live and lag > FEED_LAG_WARN_MIN:
        return Check("data_health", "Market feed", "warn", f"{text} ({lag:.0f} min ago)")
    return Check("data_health", "Market feed", "good", text)


def _minute(dt: datetime) -> int:
    local = dt.astimezone(IST)
    return local.hour * 60 + local.minute


def bars(s: Section | None) -> Check:
    if not ok(s) or s is None:
        return _err("incidents", "Bar coverage", s)
    thin = [e for e in s.get("events") or [] if "THIN" in str(e.get("type", "")).upper()]
    if thin:
        word = "minute" if len(thin) == 1 else "minutes"
        return Check("incidents", "Bar coverage", "warn", f"{len(thin)} thin {word} (THIN_MINUTE)")
    return Check("incidents", "Bar coverage", "good", "no THIN_MINUTE warning")


def alerts(s: Section | None) -> Check:
    if not ok(s) or s is None:
        return _err("incidents", "Alerts", s)
    rows = s.get("alerts") or []
    total = sum(r["n"] for r in rows if is_num(r.get("n")))
    if not rows:
        return Check("incidents", "Alerts", "good", "none today")
    tones = [tone(r.get("status")) for r in rows] + [tone(r.get("severity")) for r in rows]
    worst = "bad" if "bad" in tones else "warn" if "warn" in tones else "good"
    open_n = sum(r["n"] for r in rows if tone(r.get("status")) != "good" and is_num(r.get("n")))
    text = f"{fmt(total)} today" + (f" · {fmt(open_n)} not sent" if open_n else " · all sent")
    return Check("incidents", "Alerts", worst, text)


def recon(s: Section | None) -> Check:
    if not ok(s) or s is None:
        return _err("incidents", "Reconciliation", s)
    rows = s.get("reconciliations") or []
    if not rows:
        return Check("incidents", "Reconciliation", "", "none run yet")
    last = rows[0]
    out = fmt(last.get("outcome"))
    return Check(
        "incidents",
        "Reconciliation",
        tone(out) or "",
        f"{out} · {fmt(last.get('trigger'))} {_hm(last.get('started_at'))}",
    )


def compliance(s: Section | None, day: date) -> Check:
    if not ok(s) or s is None:
        return _err("data_health", "Compliance data", s)
    rows = [r for r in s.get("compliance_coverage") or [] if isinstance(r.get("covered_to"), date)]
    if not rows:
        return Check("data_health", "Compliance data", "warn", "none loaded")
    oldest = min(rows, key=lambda r: r["covered_to"])
    behind = (day - oldest["covered_to"]).days
    if behind <= 0:
        return Check("data_health", "Compliance data", "good", "all datasets cover this day")
    t = "" if behind == 1 else "warn"
    when = f"{oldest['covered_to']:%d %b}"
    return Check("data_health", "Compliance data", t, f"{fmt(oldest.get('dataset'))} to {when}")


def disk(s: Section | None) -> Check:
    if not ok(s) or s is None:
        return _err("disk", "Disk", s)
    vols = [v for v in s.get("volumes") or [] if is_num(v.get("used_pct"))]
    if not vols:
        return Check("disk", "Disk", "warn", "no reading")
    worst = max(vols, key=lambda v: v["used_pct"])
    t = level(float(worst["used_pct"]), 75, 90)
    return Check("disk", "Disk", t, f"{fmt(worst.get('free_gb'))} GB free on {worst.get('path')}")


def venture(s: Section | None) -> Check:
    if not ok(s) or s is None:
        return _err("pnl", "Venture stop", s)
    used = pct(s.get("venture_used"), s.get("venture_stop"))
    if used is None:
        return Check("pnl", "Venture stop", "", fmt(s.get("venture_headroom")))
    return Check("pnl", "Venture stop", level(used, 50, 80), f"{used:.1f}% used")


def checks(sections: dict[str, Section], day: date, now: datetime) -> list[Check]:
    g = sections.get
    return [
        engine(g("status")),
        kite(g("kite_login"), now),
        feed(g("data_health"), day, now),
        bars(g("incidents")),
        alerts(g("incidents")),
        recon(g("incidents")),
        venture(g("pnl")),
        compliance(g("data_health"), day),
        disk(g("disk")),
    ]


def verdict(items: list[Check]) -> tuple[str, str]:
    """('good'|'warn'|'bad', headline) for the overview."""
    bad = sum(1 for c in items if c.tone == "bad")
    warn = sum(1 for c in items if c.tone == "warn")
    if bad:
        noun = "problem" if bad == 1 else "problems"
        tail = f", {warn} to watch" if warn else ""
        return "bad", f"{bad} {noun}{tail}"
    if warn:
        return "warn", f"{warn} to watch" if warn > 1 else "1 thing to watch"
    return "good", "All checks clear"
