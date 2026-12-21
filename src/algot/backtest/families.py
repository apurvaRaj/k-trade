"""Strategy families as the research pipeline sees them: grid, defaults, neighbours, factories."""

from __future__ import annotations

import itertools
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, fields, replace
from typing import Any

from algot.domain.types import Side
from algot.strategy.base import SPEC_VERSION, Strategy
from algot.strategy.multi_v01 import GapAndGoStrategy, PreviousDayBreakoutStrategy
from algot.strategy.orb import ORB_DEFAULTS, ORB_GRID, OrbParams, OrbStrategy
from algot.strategy.v13 import (
    G1_DEFAULTS,
    G1_GRID,
    G2_DEFAULTS,
    G2_GRID,
    G1GapAndGoStrategy,
    G1Params,
    G2Params,
    G2PreviousDayBreakoutStrategy,
)
from algot.strategy.v14 import ORBT_DEFAULTS, ORBT_GRID, OrbTParams, OrbTStrategy
from algot.strategy.vwap_pullback import (
    VWAP_DEFAULTS,
    VWAP_GRID,
    VwapParams,
    VwapPullbackStrategy,
)


@dataclass(frozen=True)
class FixedParams:
    """Multi-strategy v0.1 has no tunables (section 9: numbers frozen, no tuning).

    ``index_filter`` exists only so the type matches the other params; it is unused.
    """

    index_filter: bool = True

    def key(self) -> str:
        return "multi-strategy-v0.1"


Params = OrbParams | VwapParams | FixedParams | G1Params | G2Params | OrbTParams


@dataclass(frozen=True)
class Family:
    name: str
    grid: Mapping[str, tuple[Any, ...]]
    defaults: Params
    numeric: tuple[str, ...]  # tunables moved +-20% in the robustness test (spec 9.1)
    make: Callable[[Side, Any], Strategy]
    a10_applies: bool = True  # spec v1.3 section 10 removes the running-cost gate for G1, G2
    # The family whose one holdout run this family spends (spec v1.4 section 5: ORB-T is a
    # revised ORB and uses ORB's holdout). None = its own name.
    holdout_family: str | None = None
    spec_version: str = SPEC_VERSION  # the spec whose rules the family follows

    @property
    def holdout_name(self) -> str:
        return self.holdout_family or self.name

    def combos(self) -> list[Params]:
        names = list(self.grid)
        out: list[Params] = []
        for values in itertools.product(*(self.grid[n] for n in names)):
            out.append(replace(self.defaults, **dict(zip(names, values, strict=True))))
        return out

    def grid_position(self, p: Params) -> tuple[int, ...] | None:
        pos: list[int] = []
        for n, values in self.grid.items():
            v = getattr(p, n)
            if v not in values:
                return None
            pos.append(values.index(v))
        return tuple(pos)

    def neighbours(self, p: Params) -> list[Params]:
        """Combinations one step away along one numeric tunable (spec 8.3 smoothing).

        Categorical tunables (stop type, target) have no order, so they have no neighbours.
        """
        out: list[Params] = []
        for n in self.numeric:
            values = self.grid[n]
            i = values.index(getattr(p, n))
            for j in (i - 1, i + 1):
                if 0 <= j < len(values):
                    out.append(replace(p, **{n: values[j]}))
        return out

    def distance_from_default(self, p: Params) -> int:
        return sum(1 for f in fields(p) if getattr(p, f.name) != getattr(self.defaults, f.name))

    def robustness_variants(self, p: Params) -> list[tuple[str, Params]]:
        """Each numeric tunable moved 20% either way, one at a time (off-grid allowed)."""
        out: list[tuple[str, Params]] = []
        for n in self.numeric:
            v = getattr(p, n)
            for mult, tag in ((0.8, "-20%"), (1.2, "+20%")):
                nv: Any = round(v * mult) if isinstance(v, int) else round(v * mult, 6)
                if isinstance(v, int) and n == "m":
                    nv = min(nv, 30)
                out.append((f"{n} {tag} ({v}->{nv})", replace(p, **{n: nv})))
        return out

    def factory(self, side: Side, p: Params) -> Callable[[], Sequence[Strategy]]:
        return lambda: [self.make(side, p)]


ORB = Family("orb", ORB_GRID, ORB_DEFAULTS, ("n", "k"), OrbStrategy)
VWAP = Family("vwap", VWAP_GRID, VWAP_DEFAULTS, ("beta", "k_v", "m"), VwapPullbackStrategy)
# Multi-strategy v0.1 (single-run Gate 1 only; no grid, so no walk-forward or holdout use).
GAP_GO = Family("gap_go", {}, FixedParams(), (), lambda side, _p: GapAndGoStrategy(side))
PDB = Family("pdb", {}, FixedParams(), (), lambda side, _p: PreviousDayBreakoutStrategy(side))
# Spec v1.3 families (frozen 18 Dec 2026). A10 is removed for them (section 10).
G1 = Family("g1", G1_GRID, G1_DEFAULTS, ("g", "k"), G1GapAndGoStrategy, a10_applies=False)
G2 = Family(
    "g2", G2_GRID, G2_DEFAULTS, ("k", "s"), G2PreviousDayBreakoutStrategy, a10_applies=False
)
# Spec v1.4 (draft until frozen): revised ORB, spends ORB's holdout; A10 removed (v1.3 s10).
ORB_T = Family(
    "orb_t",
    ORBT_GRID,
    ORBT_DEFAULTS,
    ("n", "k"),
    OrbTStrategy,
    a10_applies=False,
    holdout_family="orb",
    spec_version="1.4",
)
FAMILIES = {f.name: f for f in (ORB, VWAP, GAP_GO, PDB, G1, G2, ORB_T)}


def parse_params(family: Family, text: str) -> Params:
    """``n=15,k=2,stop=or_mid`` -> params (unspecified values keep the defaults)."""
    p = family.defaults
    if not text:
        return p
    for part in text.split(","):
        k, _, v = part.partition("=")
        k = k.strip()
        cur = getattr(p, k)
        val: Any
        if isinstance(cur, bool):
            val = v.strip().lower() in ("1", "true", "yes")
        elif isinstance(cur, int):
            val = int(v)
        elif isinstance(cur, float):
            val = float(v)
        else:
            val = v.strip()
        p = replace(p, **{k: val})
    return p


__all__ = [
    "FAMILIES",
    "G1",
    "G2",
    "GAP_GO",
    "ORB",
    "ORB_T",
    "PDB",
    "VWAP",
    "Family",
    "Params",
    "parse_params",
]
