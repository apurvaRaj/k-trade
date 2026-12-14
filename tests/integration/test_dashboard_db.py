"""Dashboard against a real database (ADR-0024)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from algot.dashboard.app import create_app
from algot.dashboard.export import export
from algot.dashboard.queries import snapshot

pytestmark = pytest.mark.db

DAY = date(2026, 12, 14)
NOW = datetime(2026, 12, 14, 4, 0, tzinfo=UTC)  # 09:30 IST


def _seed(db: Engine) -> None:
    with db.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO events (type, payload, occurred_at) VALUES "
                '(\'BROKER_LOGIN\', \'{"source": "token_file", '
                '"expires_at": "2026-12-15T00:30:00+00:00"}\', :t), '
                "('UNIVERSE_EXCLUSIONS', "
                '\'{"day": "2026-12-14", "mode": "paper", "members": [1, 2], '
                '"excluded": 3, "reason_counts": {"BANNED": 3}}\', :t), '
                "('BREAKER_TRIPPED', '{\"breaker\": \"x\"}', :t)"
            ),
            {"t": NOW},
        )
        conn.execute(
            text(
                "INSERT INTO trading_calendar (trade_date, session_type, open_time, close_time) "
                "VALUES (:d, 'NORMAL', '09:15', '15:30') ON CONFLICT DO NOTHING"
            ),
            {"d": DAY},
        )
        conn.execute(
            text(
                "INSERT INTO daily_ledger (trade_date, run_mode, trades, net_pnl_est) "
                "VALUES (:d, 'paper', 4, -1500) ON CONFLICT DO NOTHING"
            ),
            {"d": DAY},
        )
        conn.execute(
            text(
                "INSERT INTO running_costs (incurred_on, category, amount_inr) "
                "VALUES (:d, 'vps', 500)"
            ),
            {"d": DAY},
        )


def test_snapshot_reads_audit_records(migrated_db: Engine) -> None:
    _seed(migrated_db)
    data = snapshot(migrated_db, DAY, NOW, Decimal(25000))
    assert all("error" not in section for section in data.values()), data
    assert data["kite_login"]["state"] == "valid"
    assert data["universe"]["latest"]["members"] == 2
    assert data["pnl"]["venture_used"] == Decimal(2000)
    assert data["pnl"]["venture_headroom"] == Decimal(23000)
    assert [e["type"] for e in data["incidents"]["events"]] == ["BREAKER_TRIPPED"]


def test_app_serves_read_only_pages(migrated_db: Engine) -> None:
    client = TestClient(create_app(migrated_db, Decimal(25000), clock=lambda: NOW))
    assert client.get("/healthz").json() == {"status": "ok"}
    page = client.get("/", params={"day": "2026-12-14"})
    assert page.status_code == 200
    assert "Kite login" in page.text
    assert client.get("/api/snapshot", params={"day": "2026-12-14"}).status_code == 200
    assert client.get("/", params={"day": "bad"}).status_code == 422
    assert client.post("/").status_code == 405
    assert client.get("/docs").status_code == 404


def test_dashboard_role_can_read_every_table_the_queries_use(migrated_db: Engine) -> None:
    with migrated_db.connect() as conn, conn.begin():
        conn.execute(text("SET LOCAL ROLE algot_dashboard"))
        for table in (
            "events",
            "runs",
            "orders",
            "positions",
            "instruments",
            "universe_members",
            "universe_snapshots",
            "candles_1m",
            "compliance_coverage",
            "alerts_outbox",
            "reconciliations",
            "daily_ledger",
            "running_costs",
            "trading_calendar",
        ):
            conn.execute(text(f"SELECT 1 FROM {table} LIMIT 1"))


def test_export_writes_static_pages_for_trading_days(migrated_db: Engine, tmp_path: Path) -> None:
    _seed(migrated_db)
    written = export(migrated_db, tmp_path, today=DAY, now=NOW, days=3, venture_stop=Decimal(25000))
    names = sorted(p.name for p in written)
    assert "index.html" in names
    assert "2026-12-14.html" in names
    page = (tmp_path / "2026-12-14.html").read_text(encoding="utf-8")
    assert "Static snapshot" in page
    assert "Disk" in page
    assert "2026-12-14.html" in (tmp_path / "index.html").read_text(encoding="utf-8")
