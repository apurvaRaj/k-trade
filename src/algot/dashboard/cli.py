"""``algot dashboard serve``: the read-only dashboard (ADR-0024).

Binds to loopback by default and refuses wildcard addresses; reach it over Tailscale (bind to
the Tailscale address) or an SSH tunnel. It needs ALGOT_DATABASE_URL, which on the server
should be the login user granted ``algot_dashboard``.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from algot.settings import ConfigError, Settings

WILDCARD_HOSTS = ("0.0.0.0", "::", "")  # noqa: S104


def add_parser(sub: Any, common: Callable[[argparse.ArgumentParser], None]) -> None:
    dash = sub.add_parser("dashboard", help="read-only dashboard (ADR-0024)")
    dash_sub = dash.add_subparsers(dest="dashboard_command", required=True)
    serve = dash_sub.add_parser("serve", help="serve the dashboard")
    common(serve)
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8080)


def run(args: argparse.Namespace, settings: Settings) -> int:
    import uvicorn  # imported here so other commands do not load the web stack

    from algot.dashboard.app import create_app
    from algot.persistence.db import create_db_engine

    if args.host in WILDCARD_HOSTS:
        raise ConfigError(
            "the dashboard must not bind to all interfaces; use 127.0.0.1 or a Tailscale address"
        )
    db = create_db_engine(settings.require_database_url())
    app = create_app(db, settings.config.capital.venture_stop_inr)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0
