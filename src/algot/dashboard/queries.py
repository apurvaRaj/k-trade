"""Read-only queries for the dashboard (ADR-0024).

Every query is a SELECT. Each section is fetched on its own and a failure becomes
``{"error": ...}`` for that section only, so one slow or missing table never blanks the page.
Nothing here is mode-specific: paper and live rows are read the same way (hard rule 11).
Never selects ``broker_sessions``.
"""

from __future__ import annotations

import logging
import shutil
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection, Engine, text

from algot.clock import IST

log = logging.getLogger(__name__)

Section = dict[str, Any]
PAYLOAD_CHARS = 200
CANDLE_TIMEOUT_MS = 5000
CHART_MAX_SYMBOLS = 12  # traded stocks charted per day, in order of the first order


def day_bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time.min, tzinfo=IST)
    return start, start + timedelta(days=1)


def _rows(conn: Connection, sql: str, **params: Any) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(text(sql), params).mappings()]


def _status(conn: Connection, day: date, now: datetime) -> Section:
    start, end = day_bounds(day)
    return {
        "calendar": _rows(
            conn,
            "SELECT session_type, open_time, close_time, note FROM trading_calendar "
            "WHERE trade_date = :d",
            d=day,
        ),
        "runs": _rows(
            conn,
            "SELECT mode, status, started_at, ended_at, notes FROM runs "
            "WHERE started_at >= :s AND started_at < :e ORDER BY started_at DESC LIMIT 10",
            s=start,
            e=end,
        ),
        "session_events": _rows(
            conn,
            "SELECT type, occurred_at FROM events WHERE type IN ('SESSION_START', 'SESSION_END') "
            "AND occurred_at >= :s AND occurred_at < :e ORDER BY id DESC LIMIT 10",
            s=start,
            e=end,
        ),
        "now": now,
    }


def _universe(conn: Connection, day: date, now: datetime) -> Section:
    latest = _rows(
        conn,
        "SELECT occurred_at, payload->>'mode' AS mode, payload->'reason_counts' AS reasons, "
        "payload->>'excluded' AS excluded, jsonb_array_length(payload->'members') AS members "
        "FROM events WHERE type = 'UNIVERSE_EXCLUSIONS' AND payload->>'day' = :d "
        "ORDER BY id DESC LIMIT 1",
        d=day.isoformat(),
    )
    members = _rows(
        conn,
        "SELECT i.tradingsymbol AS symbol, m.filter_values->>'bucket' AS bucket, "
        "(m.filter_values->>'atr_pct')::float AS atr_pct, "
        "(m.filter_values->>'short_eligible')::boolean AS short_ok "
        "FROM universe_snapshots s JOIN universe_members m ON m.snapshot_id = s.id "
        "JOIN instruments i ON i.instrument_token = m.instrument_token "
        "WHERE s.trade_date = :d ORDER BY i.tradingsymbol LIMIT 300",
        d=day,
    )
    return {"latest": latest[0] if latest else None, "members": members}


def _positions_orders(conn: Connection, day: date, now: datetime) -> Section:
    start, end = day_bounds(day)
    return {
        "positions": _rows(
            conn,
            "SELECT i.tradingsymbol AS symbol, p.intended_side AS side, p.state, p.net_qty, "
            "p.avg_entry, p.realised_pnl, p.net_pnl, p.opened_at, p.closed_at "
            "FROM positions p JOIN instruments i ON i.instrument_token = p.instrument_token "
            "WHERE p.opened_at >= :s AND p.opened_at < :e ORDER BY p.opened_at DESC LIMIT 100",
            s=start,
            e=end,
        ),
        "orders": _rows(
            conn,
            "SELECT created_at, tradingsymbol AS symbol, leg, transaction_type AS side, qty, "
            "filled_qty, limit_price, submission, broker_status, modify_count FROM orders "
            "WHERE created_at >= :s AND created_at < :e ORDER BY created_at DESC LIMIT 100",
            s=start,
            e=end,
        ),
    }


def _stock_charts(conn: Connection, day: date, now: datetime) -> Section:
    """One-minute bars, fills, positions and working exit orders for each stock traded today.

    Bars are the closed minutes the engine stored (source ``live``, or ``kite_hist`` for a past
    day that has no live bars), so a chart trails the market by about a minute: the dashboard
    reads the database only and never sees ticks (ADR-0024).
    """
    start, end = day_bounds(day)
    traded = _rows(
        conn,
        "SELECT o.instrument_token AS token, min(o.tradingsymbol) AS symbol, "
        "min(o.created_at) AS first_order FROM orders o "
        "WHERE o.created_at >= :s AND o.created_at < :e AND o.leg <> 'TEST' "
        "GROUP BY o.instrument_token ORDER BY first_order LIMIT :n",
        s=start,
        e=end,
        n=CHART_MAX_SYMBOLS,
    )
    tokens = [int(t["token"]) for t in traded]
    if not tokens:
        return {"symbols": []}
    conn.execute(text(f"SET LOCAL statement_timeout = {CANDLE_TIMEOUT_MS}"))
    bars = _rows(
        conn,
        "SELECT DISTINCT ON (instrument_token, ts) instrument_token AS token, ts, open, high, "
        "low, close, volume FROM candles_1m WHERE ts >= :s AND ts < :e "
        "AND source IN ('live', 'kite_hist') AND instrument_token = ANY(:t) "
        "ORDER BY instrument_token, ts, (source = 'live') DESC",
        s=start,
        e=end,
        t=tokens,
    )
    fills = _rows(
        conn,
        "SELECT o.instrument_token AS token, o.leg, e.exchange_ts AS ts, e.price, e.signed_qty "
        "FROM executions e JOIN orders o ON o.id = e.order_id "
        "WHERE e.exchange_ts >= :s AND e.exchange_ts < :e AND o.instrument_token = ANY(:t) "
        "ORDER BY e.exchange_ts",
        s=start,
        e=end,
        t=tokens,
    )
    positions = _rows(
        conn,
        "SELECT instrument_token AS token, intended_side AS side, state, net_qty, avg_entry, "
        "net_pnl, opened_at, closed_at FROM positions "
        "WHERE opened_at >= :s AND opened_at < :e AND instrument_token = ANY(:t) "
        "ORDER BY opened_at",
        s=start,
        e=end,
        t=tokens,
    )
    working = _rows(
        conn,
        "SELECT instrument_token AS token, leg, transaction_type AS side, limit_price, "
        "trigger_price FROM orders WHERE created_at >= :s AND created_at < :e "
        "AND instrument_token = ANY(:t) AND leg IN ('STOP', 'FLATTEN', 'EMERGENCY_EXIT') "
        "AND submission = 'ACKED' AND broker_status IN ('OPEN', 'TRIGGER_PENDING') "
        "ORDER BY created_at",
        s=start,
        e=end,
        t=tokens,
    )
    symbols = []
    for t in traded:
        tok = int(t["token"])
        symbols.append(
            {
                "symbol": t["symbol"],
                "bars": [b for b in bars if int(b["token"]) == tok],
                "fills": [f for f in fills if int(f["token"]) == tok],
                "positions": [p for p in positions if int(p["token"]) == tok],
                "working": [w for w in working if int(w["token"]) == tok],
            }
        )
    return {"symbols": symbols, "truncated": len(traded) >= CHART_MAX_SYMBOLS}


def _pnl(conn: Connection, day: date, now: datetime, venture_stop: Decimal) -> Section:
    ledger = _rows(
        conn,
        "SELECT trade_date, run_mode, trades, realised_pnl_est, charges_est, net_pnl_est, "
        "pnl_broker, pnl_contract_note, peak_exposure, peak_daily_loss FROM daily_ledger "
        "WHERE trade_date <= :d ORDER BY trade_date DESC, run_mode LIMIT 20",
        d=day,
    )
    totals = _rows(
        conn,
        "SELECT run_mode, COALESCE(sum(net_pnl_est), 0) AS net FROM daily_ledger GROUP BY run_mode",
    )
    costs = conn.execute(
        text("SELECT COALESCE(sum(amount_inr), 0) FROM running_costs")
    ).scalar_one()
    net = sum((Decimal(t["net"]) for t in totals), Decimal(0))
    used = Decimal(costs) - net
    return {
        "ledger": ledger,
        "net_total": net,
        "running_costs": Decimal(costs),
        "venture_stop": venture_stop,
        "venture_used": max(used, Decimal(0)),
        "venture_headroom": venture_stop - max(used, Decimal(0)),
    }


def _incidents(conn: Connection, day: date, now: datetime) -> Section:
    start, end = day_bounds(day)
    events = _rows(
        conn,
        "SELECT occurred_at, type, left(payload::text, :n) AS payload FROM events "
        "WHERE occurred_at >= :s AND occurred_at < :e AND type NOT IN "
        "('UNIVERSE_EXCLUSIONS', 'SESSION_START', 'SESSION_END', 'BROKER_LOGIN') "
        "ORDER BY id DESC LIMIT 60",
        n=PAYLOAD_CHARS,
        s=start,
        e=end,
    )
    alerts = _rows(
        conn,
        "SELECT severity, status, count(*) AS n FROM alerts_outbox "
        "WHERE created_at >= :s AND created_at < :e GROUP BY severity, status ORDER BY 1, 2",
        s=start,
        e=end,
    )
    recon = _rows(
        conn,
        "SELECT trigger, outcome, started_at FROM reconciliations "
        "WHERE started_at >= :s AND started_at < :e ORDER BY started_at DESC LIMIT 10",
        s=start,
        e=end,
    )
    return {"events": events, "alerts": alerts, "reconciliations": recon}


def _data_health(conn: Connection, day: date, now: datetime) -> Section:
    start, end = day_bounds(day)
    coverage = _rows(
        conn,
        "SELECT dataset, part, max(trade_date) AS covered_to FROM compliance_coverage "
        "GROUP BY dataset, part ORDER BY dataset, part",
    )
    conn.execute(text(f"SET LOCAL statement_timeout = {CANDLE_TIMEOUT_MS}"))
    candles = _rows(
        conn,
        "SELECT source, count(*) AS bars, count(DISTINCT instrument_token) AS symbols, "
        "max(ts) AS last_bar FROM candles_1m WHERE ts >= :s AND ts < :e GROUP BY source",
        s=start,
        e=end,
    )
    return {"candles": candles, "compliance_coverage": coverage}


def _kite_login(conn: Connection, day: date, now: datetime) -> Section:
    rows = _rows(
        conn,
        "SELECT occurred_at, payload->>'source' AS source, payload->>'expires_at' AS expires_at "
        "FROM events WHERE type = 'BROKER_LOGIN' ORDER BY id DESC LIMIT 1",
    )
    if not rows:
        return {"state": "no login recorded"}
    row = rows[0]
    expires = datetime.fromisoformat(row["expires_at"]) if row["expires_at"] else None
    state = "valid" if expires and expires > now else "expired"
    return {"state": state, **row}


def disk_usage(paths: tuple[str, ...]) -> Section:
    """Free space of each path, from the host the dashboard runs on (not the database)."""
    rows: list[dict[str, Any]] = []
    for path in paths:
        try:
            total, used, free = shutil.disk_usage(path)
        except OSError as exc:
            rows.append({"path": path, "error": type(exc).__name__})
            continue
        rows.append(
            {
                "path": path,
                "free_gb": round(free / 1e9, 1),
                "used_pct": round(100 * used / total, 1) if total else None,
                "total_gb": round(total / 1e9, 1),
            }
        )
    return {"volumes": rows}


def snapshot(
    db: Engine,
    day: date,
    now: datetime,
    venture_stop: Decimal,
    disk_paths: tuple[str, ...] = ("/",),
) -> dict[str, Section]:
    """All sections for one day. Each DB section runs in its own read-only transaction."""
    sections: dict[str, Callable[[Connection], Section]] = {
        "status": lambda c: _status(c, day, now),
        "universe": lambda c: _universe(c, day, now),
        "positions_orders": lambda c: _positions_orders(c, day, now),
        "stock_charts": lambda c: _stock_charts(c, day, now),
        "pnl": lambda c: _pnl(c, day, now, venture_stop),
        "incidents": lambda c: _incidents(c, day, now),
        "data_health": lambda c: _data_health(c, day, now),
        "kite_login": lambda c: _kite_login(c, day, now),
    }
    out: dict[str, Section] = {}
    for name, fn in sections.items():
        try:
            with db.connect() as conn, conn.begin():
                conn.execute(text("SET TRANSACTION READ ONLY"))
                out[name] = fn(conn)
        except Exception as exc:
            log.warning("dashboard: section %s failed: %s", name, type(exc).__name__)
            out[name] = {"error": type(exc).__name__}
    out["disk"] = disk_usage(disk_paths)
    return out
