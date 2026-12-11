from __future__ import annotations

from pathlib import Path

import pytest

from algot.cli import main
from algot.engine.app import ExitCode
from tests.conftest import CONFIG_DIR


def test_config_validate_prints_hash(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["config", "validate", "--env", "paper", "--config-dir", str(CONFIG_DIR)]) == 0
    out = capsys.readouterr().out
    assert "config OK: environment=paper hash=" in out


def test_config_validate_reports_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "base.yaml").write_text((CONFIG_DIR / "base.yaml").read_text())
    (tmp_path / "paper.yaml").write_text("risk:\n  max_open_positions: 9\n")
    code = main(["config", "validate", "--env", "paper", "--config-dir", str(tmp_path)])
    assert code == ExitCode.CONFIG_ERROR
    assert "hard ceiling" in capsys.readouterr().err


def test_live_needs_confirm_flag(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["config", "validate", "--env", "live"]) == ExitCode.CONFIG_ERROR
    assert "--confirm-live" in capsys.readouterr().err


def test_unknown_environment_rejected_by_parser() -> None:
    with pytest.raises(SystemExit):
        main(["config", "validate", "--env", "prod"])
