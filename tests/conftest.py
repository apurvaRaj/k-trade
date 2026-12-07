"""Shared fixtures.

Tests marked ``db`` need PostgreSQL 16 at ALGOT_TEST_DATABASE_URL. The database is wiped and
migrated once per session. Without the variable they are skipped, unless ALGOT_REQUIRE_DB=1
(set in CI), in which case they fail: CI must never pass by skipping the database tests.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import Engine, text

from algot.persistence.db import alembic_config, create_db_engine
from algot.settings import Settings, load_settings

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = REPO_ROOT / "config"


def _db_url() -> str | None:
    return os.environ.get("ALGOT_TEST_DATABASE_URL")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if _db_url():
        return
    if os.environ.get("ALGOT_REQUIRE_DB") == "1":
        raise pytest.UsageError("ALGOT_REQUIRE_DB=1 but ALGOT_TEST_DATABASE_URL is not set")
    skip = pytest.mark.skip(reason="ALGOT_TEST_DATABASE_URL not set")
    for item in items:
        if "db" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(scope="session")
def db_url() -> str:
    url = _db_url()
    assert url is not None
    return url


def reset_database(url: str) -> None:
    engine = create_db_engine(url)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    engine.dispose()


@pytest.fixture(scope="session")
def migrated_db(db_url: str) -> Iterator[Engine]:
    """A database at the migration head, shared by the session."""
    reset_database(db_url)
    cfg = alembic_config(db_url)
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "head")
    engine = create_db_engine(db_url)
    yield engine
    engine.dispose()


@pytest.fixture
def settings() -> Settings:
    return load_settings("paper", CONFIG_DIR, environ={})
