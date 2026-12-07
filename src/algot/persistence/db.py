"""Database connection helpers shared by the engine, jobs and migrations."""

from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine

REPO_ROOT = Path(__file__).resolve().parents[3]
ALEMBIC_INI = REPO_ROOT / "alembic.ini"


class SchemaNotCurrentError(Exception):
    """The database is not at the migration head this code expects."""


def sqlalchemy_url(url: str) -> str:
    """Normalise a PostgreSQL URL to the psycopg 3 driver for SQLAlchemy."""
    for prefix in ("postgresql+psycopg://", "postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url.removeprefix(prefix)
    raise ValueError("database URL must be a postgresql:// URL")


def libpq_url(url: str) -> str:
    """Plain libpq conninfo URL, for raw psycopg connections (the engine lock)."""
    return "postgresql://" + sqlalchemy_url(url).removeprefix("postgresql+psycopg://")


def create_db_engine(url: str) -> Engine:
    return create_engine(sqlalchemy_url(url), pool_pre_ping=True)


def alembic_config(url: str | None = None) -> Config:
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("script_location", str(REPO_ROOT / "migrations"))
    if url is not None:
        # ConfigParser interpolation: escape % in passwords.
        cfg.set_main_option("sqlalchemy.url", sqlalchemy_url(url).replace("%", "%%"))
    return cfg


def head_revision() -> str:
    head = ScriptDirectory.from_config(alembic_config()).get_current_head()
    if head is None:
        raise SchemaNotCurrentError("no migrations found")
    return head


def assert_schema_current(engine: Engine) -> str:
    """Refuse to run against a database that is behind or ahead of this code's migrations."""
    expected = head_revision()
    with engine.connect() as conn:
        current = MigrationContext.configure(conn).get_current_revision()
    if current != expected:
        raise SchemaNotCurrentError(
            f"database schema is at {current!r}, code expects {expected!r}; "
            "run `uv run alembic upgrade head`"
        )
    return current
