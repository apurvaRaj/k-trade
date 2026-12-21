"""``algot backtest`` without a database (synthetic data, --no-record)."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from algot.backtest import cli as bt_cli
from algot.backtest import walkforward
from algot.backtest.families import ORB
from algot.cli import main
from algot.engine.app import ExitCode


def _args(*extra: str) -> list[str]:
    return ["backtest", *extra, "--env", "backtest", "--family", "orb", "--synthetic"]


def test_run_synthetic(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(
        [
            *_args("run"),
            "--synthetic-days",
            "40",
            "--synthetic-instruments",
            "4",
            "--no-record",
            "--out",
            str(tmp_path),
            "--params",
            "k=1.5",
            "--side",
            "long",
        ]
    )
    assert code == 0
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    run_dir = Path(out["out"])
    assert (run_dir / "trades.csv").read_text().startswith("family,side")
    assert "summary" in json.loads((run_dir / "summary.json").read_text())


def test_research_synthetic(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    real = bt_cli.run_research
    monkeypatch.setattr(walkforward, "TRAIN_MONTHS", 2)
    monkeypatch.setattr(walkforward, "HOLDOUT_MONTHS", 1)

    def small(*a: Any, **kw: Any) -> Any:
        return real(*a, **kw, combos=[ORB.defaults, replace(ORB.defaults, k=1.5)])

    monkeypatch.setattr(bt_cli, "run_research", small)
    code = main(
        [
            *_args("research"),
            "--synthetic-days",
            "120",
            "--synthetic-instruments",
            "3",
            "--no-record",
            "--out",
            str(tmp_path),
        ]
    )
    assert code == 0
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    report = json.loads((Path(out["out"]) / "report.json").read_text())
    assert report["meta"]["synthetic"] is True
    assert report["meta"]["family"] == "orb"
    assert (Path(out["out"]) / "report.md").read_text().startswith("# M3 research report")


def _without_research_dates(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the CLI as if research.data_start and research.d_end were not set in config."""
    real_run = bt_cli.run

    def run(args: Any, settings: Any) -> int:
        research = settings.config.research.model_copy(update={"data_start": None, "d_end": None})
        config = settings.config.model_copy(update={"research": research})
        return real_run(args, settings.model_copy(update={"config": config}))

    monkeypatch.setattr(bt_cli, "run", run)


def test_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _without_research_dates(monkeypatch)
    no_record = ["backtest", "run", "--env", "backtest", "--family", "orb", "--no-record"]
    assert main(no_record) == ExitCode.CONFIG_ERROR
    assert "--no-record" in capsys.readouterr().err
    research = ["backtest", "research", "--env", "backtest", "--family", "orb"]
    assert main(research) == ExitCode.CONFIG_ERROR
    assert "d_end" in capsys.readouterr().err
    rep = tmp_path / "r.json"
    rep.write_text("{}")
    hold = [*_args("holdout"), "--report", str(rep)]
    assert main(hold) == ExitCode.CONFIG_ERROR
    assert "--confirm-holdout" in capsys.readouterr().err
    assert main([*hold, "--confirm-holdout", "--no-record"]) == ExitCode.CONFIG_ERROR
    assert "always recorded" in capsys.readouterr().err


def test_research_config_dates() -> None:
    from datetime import date

    from pydantic import ValidationError

    from algot.settings import ResearchConfig

    assert ResearchConfig(data_start=date(2023, 1, 2), d_end=date(2026, 11, 30)).d_end
    with pytest.raises(ValidationError, match="before"):
        ResearchConfig(data_start=date(2026, 1, 2), d_end=date(2025, 1, 1))


@pytest.mark.parametrize("family", ["gap_go", "pdb"])
def test_run_multi_strategy_synthetic(
    family: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        [
            "backtest", "run", "--env", "backtest", "--family", family, "--synthetic",
            "--synthetic-days", "60", "--synthetic-instruments", "4",
            "--no-record", "--out", str(tmp_path),
        ]
    )  # fmt: skip
    assert code == 0
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert (Path(out["out"]) / "trades.csv").read_text().startswith("family,side")


def test_multi_strategy_refuses_research(tmp_path: Path) -> None:
    argv = [
        "backtest", "research", "--env", "backtest", "--family", "pdb",
        "--synthetic", "--no-record", "--out", str(tmp_path),
    ]  # fmt: skip
    assert main(argv) == ExitCode.CONFIG_ERROR


def test_precheck_synthetic(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """F0 writes counts only (no P&L) and a verdict by the pre-registered rule."""
    monkeypatch.setattr(walkforward, "TRAIN_MONTHS", 2)
    monkeypatch.setattr(walkforward, "HOLDOUT_MONTHS", 1)
    code = main(
        [
            "backtest", "precheck", "--env", "backtest", "--synthetic",
            "--synthetic-days", "120", "--synthetic-instruments", "3",
            "--no-record", "--out", str(tmp_path),
        ]
    )  # fmt: skip
    assert code == 0
    md = (next(tmp_path.iterdir()) / "precheck.md").read_text()
    assert "F0 cost-rule pre-check" in md
    assert "300" in md
    assert "net" not in md.lower().replace("network", "")  # counts only, no P&L


def test_precheck_orb_t_synthetic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """F0-T runs ORB-T with plain ORB as a reference; unknown families are refused."""
    monkeypatch.setattr(walkforward, "TRAIN_MONTHS", 2)
    monkeypatch.setattr(walkforward, "HOLDOUT_MONTHS", 1)
    base = [
        "backtest", "precheck", "--env", "backtest", "--synthetic",
        "--synthetic-days", "120", "--synthetic-instruments", "3",
        "--no-record", "--out", str(tmp_path),
    ]  # fmt: skip
    assert main([*base, "--families", "orb_t"]) == 0
    out = json.loads((next(tmp_path.iterdir()) / "precheck.json").read_text())
    assert set(out["summary"]) <= {"orb_t", "orb"}
    assert main([*base, "--families", "nope"]) == ExitCode.CONFIG_ERROR
