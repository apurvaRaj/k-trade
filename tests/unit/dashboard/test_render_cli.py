from __future__ import annotations

import argparse
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from algot.dashboard import cli, render
from algot.settings import ConfigError, load_settings
from tests.conftest import CONFIG_DIR


def test_render_escapes_values_and_shows_section_errors() -> None:
    sections = {name: {"error": "OperationalError"} for name in render.ORDER}
    sections["kite_login"] = {"state": "<script>alert(1)</script>"}
    html = render.page(date(2026, 12, 14), datetime(2026, 12, 14, tzinfo=UTC), sections)
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html
    assert html.count("<script") == 1  # only the page's own inline script
    assert "unavailable (OperationalError)" in html


def test_fmt_values() -> None:
    assert render.fmt(None) == "-"
    assert render.fmt(Decimal("1234.5")) == "1,234.50"
    assert render.fmt({"a": 1}) == "a: 1"


@pytest.mark.parametrize("host", ["0.0.0.0", "::", ""])  # noqa: S104
def test_serve_refuses_wildcard_hosts(host: str) -> None:
    settings = load_settings(
        "paper", CONFIG_DIR, environ={"ALGOT_DATABASE_URL": "postgresql://u:p@localhost/d"}
    )
    args = argparse.Namespace(dashboard_command="serve", host=host, port=8080, disk_path=None)
    with pytest.raises(ConfigError, match="all interfaces"):
        cli.run(args, settings)


def test_disk_section_reports_free_space_and_bad_paths() -> None:
    from algot.dashboard.queries import disk_usage

    out = disk_usage(("/", "/no/such/path"))["volumes"]
    assert out[0]["free_gb"] >= 0
    assert out[1]["error"] == "FileNotFoundError"
