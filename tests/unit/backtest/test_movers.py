"""Day-end movers report (diagnostics only)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from algot.backtest.movers import MoverRow, movers_report, rows_csv, rows_markdown
from algot.backtest.synthetic import SyntheticConfig, make_dataset
from algot.cli import main
from algot.engine.app import ExitCode


def test_report_ranks_and_explains() -> None:
    ds = make_dataset(SyntheticConfig(days=40, instruments=8))
    seen_proposal = False
    for day in ds.sessions()[25:]:
        rows = movers_report(ds, day, top=3)
        gainers = [r for r in rows if r.kind == "gainer"]
        losers = [r for r in rows if r.kind == "loser"]
        assert len(gainers) <= 3
        assert len(losers) <= 3
        assert [r.change for r in gainers] == sorted((r.change for r in gainers), reverse=True)
        assert all(r.change > 0 for r in gainers)
        assert all(r.change < 0 for r in losers)
        for r in rows:
            if r.universe == "member":
                assert r.orb != "-"
                assert r.vwap != "-"
            else:
                assert r.orb == "-"
                assert r.vwap == "-"
            seen_proposal |= "signal" in r.orb or "refused" in r.orb
    assert seen_proposal  # the sizing path ran at least once
    md = rows_markdown(rows, day)
    assert md.startswith(f"# Movers report, {day}")
    assert rows_csv(rows).splitlines()[0].startswith("day,kind,rank,token")


def test_report_rejects_unknown_day() -> None:
    ds = make_dataset(SyntheticConfig(days=30, instruments=4))
    with pytest.raises(ValueError, match="not a session"):
        movers_report(ds, date(2000, 1, 3))


def test_row_csv_rounding() -> None:
    r = MoverRow(date(2026, 12, 15), "gainer", 1, 1, "X", 0.1234567, 0.01, None, "member", "a", "b")
    assert r.as_csv_row()["change"] == 0.123457
    assert r.as_csv_row()["done_at_or_end"] is None


def test_cli_synthetic(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(
        [
            "backtest",
            "movers",
            "--env",
            "backtest",
            "--synthetic",
            "--top",
            "3",
            "--out",
            str(tmp_path),
        ]
    )
    assert code == 0
    assert "# Movers report" in capsys.readouterr().out
    assert len(list(tmp_path.glob("movers-*/movers.csv"))) == 1
    bad = main(["backtest", "movers", "--env", "backtest", "--synthetic", "--top", "0"])
    assert bad == ExitCode.CONFIG_ERROR
