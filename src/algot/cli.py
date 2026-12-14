"""Command-line entry point: ``algot <command>``.

M1 commands:
  algot config validate --env paper      validate config, print its hash
  algot engine --env paper               run the engine skeleton until SIGTERM

M3 commands (research backtests; see docs/backtest.md):
  algot backtest <run|research|holdout> --env backtest --family <orb|vwap> [...]

M2 commands (market data; see docs/marketdata.md):
  algot data <calendar-sync|instruments-sync|backfill|fo-membership|corporate-actions|
              halts|record|eod|completeness> --env paper [...]
  algot data <compliance-ban|compliance-bands|compliance-surveillance|compliance-coverage>
              --env paper [...]   (docs/compliance.md)
  algot kite login --env paper --token-file FILE      daily Kite login (ADR-0020)

M8 command (read-only dashboard, ADR-0024):
  algot dashboard serve --env paper [--host 127.0.0.1] [--port 8080]
  algot dashboard export --env paper --out DIR [--days 10]

M4 commands (paper trading; see docs/oms.md):
  algot paper replay --env paper (--synthetic | --recording FILE --day DATE) [...]
  algot engine --env paper                runs the scheduled daily paper session (M4c)
  algot ops <kill|flatten|pause|resume|unblock|status> --env paper [--reason TEXT] [--wait S]
Live mode additionally needs --confirm-live.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from algot.backtest import cli as backtest_cli
from algot.broker import login_cli
from algot.broker.marketdata import MarketDataError
from algot.dashboard import cli as dashboard_cli
from algot.engine import ops_cli, paper_cli
from algot.engine.app import ExitCode, run_engine
from algot.marketdata import cli as data_cli
from algot.observability import configure_logging
from algot.settings import ENVIRONMENTS, ConfigError, Settings, load_settings

DEFAULT_CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="algot", description="AlgoT trading system")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--env", choices=ENVIRONMENTS, required=True)
        p.add_argument("--config-dir", type=Path, default=DEFAULT_CONFIG_DIR)
        p.add_argument(
            "--confirm-live",
            action="store_true",
            help="required to load live configuration",
        )

    config = sub.add_parser("config", help="configuration commands")
    config_sub = config.add_subparsers(dest="config_command", required=True)
    common(config_sub.add_parser("validate", help="validate config and print its hash"))

    common(sub.add_parser("engine", help="run the trading engine"))
    data_cli.add_parser(sub, common)
    login_cli.add_parser(sub, common)
    backtest_cli.add_parser(sub, common)
    paper_cli.add_parser(sub, common)
    ops_cli.add_parser(sub, common)
    dashboard_cli.add_parser(sub, common)
    return parser


def _load(args: argparse.Namespace) -> Settings:
    return load_settings(args.env, args.config_dir, live_confirmed=args.confirm_live)


def _log_file(directory: str, command: str) -> Path:
    base = Path(directory)
    if not base.is_absolute():
        base = DEFAULT_CONFIG_DIR.parent / base
    return base / f"{command}.log"


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        settings = _load(args)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return int(ExitCode.CONFIG_ERROR)

    if args.command == "config":
        print(f"config OK: environment={args.env} hash={settings.config_hash}")
        return int(ExitCode.OK)

    log_cfg = settings.config.logging
    configure_logging(
        level=log_cfg.level,
        json_format=log_cfg.json_format,
        secrets=settings.secrets.values(),
        file_path=_log_file(log_cfg.dir, args.command)
        if log_cfg.dir and args.command == "engine"
        else None,
        max_bytes=log_cfg.max_mb * 1024 * 1024,
        backups=log_cfg.backups,
    )
    if args.command == "backtest":
        try:
            return backtest_cli.run(args, settings)
        except ConfigError as exc:
            print(f"config error: {exc}", file=sys.stderr)
            return int(ExitCode.CONFIG_ERROR)
    if args.command == "kite":
        return _broker_job(lambda: login_cli.run(args, settings))
    try:
        settings.require_database_url()
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return int(ExitCode.CONFIG_ERROR)
    if args.command == "data":
        return _broker_job(lambda: data_cli.run(args, settings))
    if args.command == "paper":
        return _broker_job(lambda: paper_cli.run(args, settings))
    if args.command == "ops":
        return ops_cli.run(args, settings)
    if args.command == "dashboard":
        return _broker_job(lambda: dashboard_cli.run(args, settings))
    return run_engine(settings)


def _broker_job(job: Callable[[], int]) -> int:
    """Run a command that talks to Kite; report expected failures in one line, no traceback."""
    try:
        return job()
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return int(ExitCode.CONFIG_ERROR)
    except MarketDataError as exc:
        print(f"Kite error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
