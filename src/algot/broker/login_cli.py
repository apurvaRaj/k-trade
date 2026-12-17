"""``algot kite login``: the manual daily Kite login for the market-data jobs (ADR-0020).

The operator logs in on Zerodha's own page and pastes the address they land on. The day's
access token goes into an owner-only env file and is never printed. The API secret and the
password stay where they are: the secret in the environment, the password with the operator.

With ``--request-file`` the address comes from a file instead of the prompt: the engine's
Telegram ``/login`` drops it there and a host unit runs this command (ADR-0026). The file is
deleted before the one-time code is spent, whatever the outcome.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable
from getpass import getpass
from pathlib import Path

from algot.broker.kite import exchange_request_token, login_url, parse_request_token
from algot.settings import ConfigError, Settings


def add_parser(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],
    common: Callable[[argparse.ArgumentParser], None],
) -> None:
    kite = sub.add_parser("kite", help="Kite session commands")
    ks = kite.add_subparsers(dest="kite_command", required=True)
    p = ks.add_parser("login", help="log in for today and save the access token")
    common(p)
    p.add_argument(
        "--token-file",
        type=Path,
        required=True,
        help="env file to write ALGOT_KITE_ACCESS_TOKEN to (replaced; readable by its owner only)",
    )
    p.add_argument(
        "--request-file",
        type=Path,
        help="read the address Zerodha redirected to from this file (deleted after reading) "
        "instead of asking for it; used by the Telegram /login flow (ADR-0026)",
    )


MAX_REQUEST_BYTES = 4096


def read_request_file(path: Path) -> str:
    """The pasted address from ``path``; the file is removed first so it is used only once."""
    try:
        with path.open("rb") as fh:
            raw = fh.read(MAX_REQUEST_BYTES + 1)
    except FileNotFoundError:
        raise ConfigError(f"no login request in {path}") from None
    finally:
        path.unlink(missing_ok=True)
    if len(raw) > MAX_REQUEST_BYTES:
        raise ConfigError(f"login request in {path} is too long")
    return raw.decode("utf-8", errors="replace")


def write_token_file(path: Path, access_token: str) -> None:
    """Replace ``path`` atomically; the token is never in a file others can read."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(f"ALGOT_KITE_ACCESS_TOKEN={access_token}\n")
    tmp.replace(path)


def run(args: argparse.Namespace, settings: Settings) -> int:
    s = settings.secrets
    if s.kite_api_key is None or s.kite_api_secret is None:
        raise ConfigError("ALGOT_KITE_API_KEY and ALGOT_KITE_API_SECRET must be set")
    if not args.token_file.parent.is_dir():  # find out before the one-time code is spent
        raise ConfigError(f"folder {args.token_file.parent} does not exist")
    key = s.kite_api_key.get_secret_value()
    if args.request_file is not None:
        request_token = parse_request_token(read_request_file(args.request_file))
        token = exchange_request_token(key, s.kite_api_secret.get_secret_value(), request_token)
        write_token_file(args.token_file, token)
        print(f"Logged in from the login request. Token saved to {args.token_file}.")
        return 0
    print("1. Open this address in your browser and log in to Kite:")
    print(f"   {login_url(key)}")
    print("2. The browser then shows a page that does not load. That is expected.")
    print("3. Copy the whole address from the address bar and paste it here within a few minutes.")
    request_token = parse_request_token(getpass("Address (nothing shows while you paste): "))
    token = exchange_request_token(key, s.kite_api_secret.get_secret_value(), request_token)
    write_token_file(args.token_file, token)
    print(f"Logged in. Token saved to {args.token_file}; it expires at 6 AM tomorrow.")
    return 0
