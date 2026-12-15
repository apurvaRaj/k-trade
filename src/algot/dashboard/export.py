"""Static end-of-day export for when the server is off (ADR-0024).

Writes one HTML page per recent trading day plus an index into a folder, from the same queries
as the live page. Open the files from disk or any file store; nothing needs the server.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from html import escape
from pathlib import Path

from sqlalchemy import Engine, text

from algot.clock import IST
from algot.dashboard import queries, render


def recent_trading_days(db: Engine, today: date, count: int) -> list[date]:
    with db.connect() as conn, conn.begin():
        conn.execute(text("SET TRANSACTION READ ONLY"))
        rows = conn.execute(
            text(
                "SELECT trade_date FROM trading_calendar WHERE trade_date <= :d "
                "AND session_type <> 'HOLIDAY' ORDER BY trade_date DESC LIMIT :n"
            ),
            {"d": today, "n": count},
        ).scalars()
        return list(rows)


def export(
    db: Engine,
    out_dir: Path,
    *,
    today: date,
    now: datetime,
    days: int,
    venture_stop: Decimal,
    disk_paths: tuple[str, ...] = ("/",),
) -> list[Path]:
    """Write ``<day>.html`` for each of the last ``days`` trading days and ``index.html``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    chosen = recent_trading_days(db, today, days)
    for day in chosen:
        sections = queries.snapshot(db, day, now, venture_stop, disk_paths)
        path = out_dir / f"{day.isoformat()}.html"
        path.write_text(render.page(day, now, sections, static=True), encoding="utf-8")
        written.append(path)
    index = out_dir / "index.html"
    index.write_text(index_page(chosen, now), encoding="utf-8")
    written.append(index)
    return written


def index_page(days: list[date], now: datetime) -> str:
    """The export's index: one link per day file, newest first, in the dashboard's style."""
    links = "".join(
        f'<li><a href="{d.isoformat()}.html"><b>{d:%a %d %b %Y}</b>'
        f"<span>{d.isoformat()}.html</span></a></li>"
        for d in days
    )
    body = (
        f'<ul class="days">{links}</ul>' if days else '<p class="empty">no trading days found</p>'
    )
    stamp = escape(now.astimezone(IST).strftime("%d %b %Y %H:%M:%S"))
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="color-scheme" content="dark">'
        f"<title>AlgoT history</title><style>{render.CSS}</style></head>"
        '<body class="index"><a class="skip" href="#main">Skip to content</a>'
        '<header class="topbar">'
        f'<div class="brand">{render.MARK}'
        '<span class="word">AlgoT<small>History</small></span></div>'
        '<div class="bar-meta"><span class="chip">Static snapshot</span></div></header>'
        '<main id="main" class="index-main"><section class="panel" aria-labelledby="h-days">'
        '<div class="ph"><h2 id="h-days">Saved days</h2>'
        f'<span class="meta">{len(days)} pages, newest first</span></div>{body}</section>'
        f"<footer><p>Read only. Generated {stamp} IST. Static snapshot: each page shows the "
        "database as it was when generated. Control stays in Telegram and the CLI.</p></footer>"
        "</main></body></html>"
    )
