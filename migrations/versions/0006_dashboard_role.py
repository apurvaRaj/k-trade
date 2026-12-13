"""Read-only dashboard role (ADR-0024).

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-13

algot_dashboard: SELECT on every table except broker_sessions (the encrypted access token).
No INSERT, UPDATE or DELETE anywhere. The login user the dashboard connects as is created at
deploy time and granted this role; it also sets default_transaction_read_only.
Tables added by later migrations must grant SELECT to it explicitly.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE_SQL = [
    """
    DO $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'algot_dashboard') THEN
            CREATE ROLE algot_dashboard NOLOGIN;
        END IF;
    END $$
    """,
    "ALTER ROLE algot_dashboard SET default_transaction_read_only = on",
    "GRANT USAGE ON SCHEMA public TO algot_dashboard",
    "GRANT SELECT ON ALL TABLES IN SCHEMA public TO algot_dashboard",
    "REVOKE ALL ON broker_sessions FROM algot_dashboard",
]

DOWNGRADE_SQL = [
    "REVOKE ALL ON ALL TABLES IN SCHEMA public FROM algot_dashboard",
    "REVOKE ALL ON SCHEMA public FROM algot_dashboard",
]


def upgrade() -> None:
    for statement in UPGRADE_SQL:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE_SQL:
        op.execute(statement)
