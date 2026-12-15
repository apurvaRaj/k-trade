"""Static end-of-day export for when the server is off (ADR-0024).

Writes one HTML page per recent trading day plus an index into a folder, from the same queries
as the live page. Open the files from disk or any file store; nothing needs the server.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from sqlalchemy import Engine, text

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
    links = "".join(f'<li><a href="{d.isoformat()}.html">{d:%a %d %b %Y}</a></li>' for d in chosen)
    index = out_dir / "index.html"
    index.write_text(
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>AlgoT history</title><style>{render.CSS}</style><body>"
        f'<header class="top"><div class="wrap"><div class="brand">{render.MARK}AlgoT'
        '<small>dashboard</small></div><div class="ro"><span class="dot"></span>Read only'
        '</div></div></header><main class="wrap"><div class="head"><div>'
        "<h1>AlgoT history</h1>"
        '<p class="note">Static snapshots, newest first.</p></div></div>'
        f'<ul class="days">{links}</ul></main></body></html>',
        encoding="utf-8",
    )
    written.append(index)
    return written
