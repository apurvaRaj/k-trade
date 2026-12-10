from __future__ import annotations

import pytest

from algot.persistence.db import alembic_config, head_revision, libpq_url, sqlalchemy_url


@pytest.mark.parametrize(
    "url",
    ["postgresql://u:p@h:5432/d", "postgresql+psycopg://u:p@h:5432/d", "postgres://u:p@h:5432/d"],
)
def test_url_normalisation(url: str) -> None:
    assert sqlalchemy_url(url) == "postgresql+psycopg://u:p@h:5432/d"
    assert libpq_url(url) == "postgresql://u:p@h:5432/d"


def test_non_postgres_url_rejected() -> None:
    with pytest.raises(ValueError, match="postgresql"):
        sqlalchemy_url("sqlite:///x.db")


def test_alembic_config_escapes_percent_in_password() -> None:
    cfg = alembic_config("postgresql://u:p%40ss@h/d")
    assert cfg.get_main_option("sqlalchemy.url") == "postgresql+psycopg://u:p%40ss@h/d"


def test_head_revision_is_market_data_schema() -> None:
    assert head_revision() == "0003"
