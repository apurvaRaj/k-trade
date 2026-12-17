"""``algot kite login``: the token reaches the file and nothing else."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from algot.broker import login_cli
from algot.broker.marketdata import AuthError
from algot.cli import main
from tests.conftest import CONFIG_DIR


@pytest.fixture
def keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALGOT_KITE_API_KEY", "key")
    monkeypatch.setenv("ALGOT_KITE_API_SECRET", "sec")
    monkeypatch.setattr(login_cli, "getpass", lambda prompt: "req1")


def _login(path: Path) -> int:
    args = ["kite", "login", "--env", "paper", "--config-dir", str(CONFIG_DIR)]
    return main([*args, "--token-file", str(path)])


@pytest.mark.usefixtures("keys")
def test_login_saves_the_token_without_printing_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(login_cli, "exchange_request_token", lambda k, s, r: f"day{k}{s}{r}")
    path = tmp_path / "kite-token.env"
    path.write_text("ALGOT_KITE_ACCESS_TOKEN=yesterday\n")
    assert _login(path) == 0
    assert path.read_text() == "ALGOT_KITE_ACCESS_TOKEN=daykeysecreq1\n"
    assert [p.name for p in tmp_path.iterdir()] == ["kite-token.env"]
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    out = capsys.readouterr()
    assert "https://kite.zerodha.com/connect/login?v=3&api_key=key" in out.out
    assert "daykeysec" not in out.out + out.err


@pytest.mark.usefixtures("keys")
def test_failed_login_keeps_the_old_file_and_prints_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(k: str, s: str, r: str) -> str:
        raise AuthError("refused")

    monkeypatch.setattr(login_cli, "exchange_request_token", refuse)
    path = tmp_path / "kite-token.env"
    path.write_text("old")
    assert _login(path) == 1
    assert path.read_text() == "old"
    assert capsys.readouterr().err == "Kite error: refused\n"


@pytest.mark.usefixtures("keys")
def test_login_needs_an_existing_folder(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _login(tmp_path / "nope" / "t.env") == 2
    assert "does not exist" in capsys.readouterr().err


def test_login_needs_key_and_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("ALGOT_KITE_API_KEY", raising=False)
    monkeypatch.delenv("ALGOT_KITE_API_SECRET", raising=False)
    assert _login(tmp_path / "t.env") == 2
    assert "ALGOT_KITE_API_SECRET" in capsys.readouterr().err


# ---------------------------------------------------------------- --request-file (ADR-0026)


def _login_from(path: Path, request: Path) -> int:
    args = ["kite", "login", "--env", "paper", "--config-dir", str(CONFIG_DIR)]
    return main([*args, "--token-file", str(path), "--request-file", str(request)])


@pytest.mark.usefixtures("keys")
def test_request_file_login_uses_and_deletes_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(login_cli, "exchange_request_token", lambda k, s, r: f"day{k}{s}{r}")
    monkeypatch.setattr(login_cli, "getpass", lambda prompt: pytest.fail("must not prompt"))
    request = tmp_path / "kite-request.txt"
    request.write_text("https://x.invalid/?request_token=tok9&status=success\n")
    path = tmp_path / "kite-token.env"
    assert _login_from(path, request) == 0
    assert path.read_text() == "ALGOT_KITE_ACCESS_TOKEN=daykeysectok9\n"
    assert not request.exists()
    out = capsys.readouterr()
    assert "daykeysec" not in out.out + out.err
    assert "kite.zerodha.com" not in out.out  # no instructions for a person


@pytest.mark.usefixtures("keys")
def test_request_file_missing_bad_or_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "kite-token.env"
    request = tmp_path / "kite-request.txt"
    assert _login_from(path, request) == 2
    assert "no login request" in capsys.readouterr().err

    request.write_text("https://x.invalid/?status=success")
    assert _login_from(path, request) == 1
    assert "no request_token" in capsys.readouterr().err
    assert not request.exists()

    request.write_text("x" * 5000)
    assert _login_from(path, request) == 2
    assert not request.exists()

    def refuse(k: str, s: str, r: str) -> str:
        raise AuthError("refused")

    monkeypatch.setattr(login_cli, "exchange_request_token", refuse)
    request.write_text("tok9\n")
    assert _login_from(path, request) == 1
    assert capsys.readouterr().err.endswith("Kite error: refused\n")
    assert not request.exists()
    assert not path.exists()
