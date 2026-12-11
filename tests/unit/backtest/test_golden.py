"""Golden backtests (FR-05, FR-16, NFR-10): same data, spec and config give byte-identical
trade lists. A change to any hash below is a behaviour change and must be explained."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest

from algot.backtest import walkforward
from algot.backtest.families import ORB, VWAP
from algot.backtest.report import trades_hash
from algot.backtest.research import run_holdout, run_research
from algot.backtest.runner import RunSpec, run_many
from algot.backtest.synthetic import SyntheticConfig, make_dataset
from algot.backtest.universe import CompliancePolicy
from algot.domain.types import Side

# 11 Dec 2026 (ADR-0019): DATA_HASH changed because DayEvidence gained band_kind and
# band_pct (the hash covers its repr). VWAP changed because missing compliance evidence now
# excludes the instrument-day: the synthetic instrument with partial evidence lost its two
# estimated trades. The exploratory policy reproduces the M3 hashes exactly (GOLDEN_ESTIMATE).
DATA_HASH = "859c1e0dbba6a08325c4772e2eab375fe8acc3dbb7c7b075eb8f32bf84d0c8ba"
GOLDEN = {
    "orb": "ea961cc2530e44a2c02675b5c4bf52ebe6fdda81bbf08a3b751f30f9f035520e",
    "vwap": "c1655390bdafa702946e9abb3249254c7ee21ca384557fedd0b80d507c73f26a",
}
GOLDEN_ESTIMATE = {
    "orb": "ea961cc2530e44a2c02675b5c4bf52ebe6fdda81bbf08a3b751f30f9f035520e",
    "vwap": "9f8cc6529bd1abdf6d21c4f0442ef835e9a9517732acc3033a8f7f65d80d1703",
}


def _factories():  # type: ignore[no-untyped-def]
    orb = replace(ORB.defaults, k=1.5)
    vwap = replace(VWAP.defaults, k_v=1.0)
    return {
        "orb": lambda: [ORB.make(Side.LONG, orb), ORB.make(Side.SHORT, orb)],
        "vwap": lambda: [VWAP.make(Side.LONG, vwap), VWAP.make(Side.SHORT, vwap)],
    }


@pytest.mark.req("FR-05", "FR-16", "NFR-10", "A-DATA-PROVENANCE")
def test_golden_trade_lists() -> None:
    ds = make_dataset(SyntheticConfig(days=90, instruments=8))
    assert ds.data_hash() == DATA_HASH
    spec = RunSpec(start=date(2025, 1, 1), end=date(2026, 1, 1))
    first = run_many(ds, _factories(), spec)
    again = run_many(make_dataset(SyntheticConfig(days=90, instruments=8)), _factories(), spec)
    for family, expected in GOLDEN.items():
        assert trades_hash(first[family].trades) == trades_hash(again[family].trades)
        assert trades_hash(first[family].trades) == expected, family
    assert first["orb"].trades
    assert first["vwap"].trades
    assert all(t.verified for r in first.values() for t in r.trades)
    explore = run_many(ds, _factories(), replace(spec, compliance=CompliancePolicy.ESTIMATE))
    for family, expected in GOLDEN_ESTIMATE.items():
        assert trades_hash(explore[family].trades) == expected, family


@pytest.mark.req("FR-18")
def test_research_pipeline_end_to_end(monkeypatch: pytest.MonkeyPatch) -> None:
    """Whole pipeline on a small grid with short windows; too few windows to gate."""
    monkeypatch.setattr(walkforward, "MIN_TRAIN_TRADES", 1)
    monkeypatch.setattr(walkforward, "TRAIN_MONTHS", 3)
    monkeypatch.setattr(walkforward, "HOLDOUT_MONTHS", 2)
    ds = make_dataset(SyntheticConfig(days=240, instruments=5, start=date(2024, 1, 1)))
    combos = [ORB.defaults, replace(ORB.defaults, k=1.5), replace(ORB.defaults, n=5, k=1.5)]
    out = run_research(
        ds,
        ORB,
        first=date(2024, 1, 1),
        d_end=ds.sessions()[-1],
        run_meta={"synthetic": True},
        resamples=1_000,
        combos=combos,
    )
    plan = out.wf.plan
    assert not plan.can_gate
    assert len(plan.windows) >= 1
    assert out.gate.status == "FAIL"
    assert "M3 cannot gate" in out.report_md
    assert (
        out.report["meta"]["searches"]
        == 2 * len(combos) + len(out.report.get("robustness", {})) + 1
    )
    for t in out.oos:  # walk-forward never reads the holdout
        assert t.day < plan.holdout_start
    params = {s: sr.final.params for s, sr in out.wf.sides.items() if sr.final.params}
    if params:
        hold = run_holdout(ds, ORB, params, plan)
        assert all(t.day >= plan.holdout_start for t in hold)
