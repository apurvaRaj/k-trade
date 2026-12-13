"""Paper is live with simulated order placement (ADR-0008, CLAUDE.md "Paper is live").

Paper and live must run the same universe, strategy, risk, OMS, exit, breaker and
reconciliation code with the same config. The only permitted difference is the order broker,
chosen in one place: ``TradingDaemon._check_order_broker`` (no live broker before M6). These
tests fail when a mode-specific config value or a new branch on the mode appears.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
import yaml
from sqlalchemy import create_engine

from algot.clock import WallClock
from algot.engine.daily import DayRefused, TradingDaemon
from algot.settings import Settings, load_settings

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "algot"
CONFIG_DIR = ROOT / "config"
ENV = {
    "ALGOT_DATABASE_URL": "postgresql://u:p@h/db",
    "ALGOT_KITE_API_KEY": "key12345",
    "ALGOT_KITE_API_SECRET": "secret12345",
    "ALGOT_KITE_ACCESS_TOKEN": "token12345",
}
MODES = frozenset({"paper", "live"})

# The only places allowed to compare a mode or environment with "paper" or "live" alone.
ALLOWED_MODE_BRANCHES = {
    ("settings.py", "load_settings"),  # live needs --confirm-live and broker secrets
    ("engine/daily.py", "_check_order_broker"),  # the order broker: the one paper/live swap
}


def _settings(mode: str) -> Settings:
    return load_settings(mode, CONFIG_DIR, live_confirmed=mode == "live", environ=ENV)


def test_paper_and_live_override_files_are_empty() -> None:
    """Any key in paper.yaml or live.yaml is a mode difference: it needs Raj's decision."""
    for name in ("paper.yaml", "live.yaml"):
        assert yaml.safe_load((CONFIG_DIR / name).read_text(encoding="utf-8")) in (None, {})


def test_paper_and_live_config_differ_only_in_the_environment() -> None:
    paper = _settings("paper").config.model_dump()
    live = _settings("live").config.model_dump()
    assert paper.pop("environment") == "paper"
    assert live.pop("environment") == "live"
    assert paper == live


def _daemon(mode: str) -> TradingDaemon:
    db = create_engine("postgresql+psycopg://u:p@localhost/never_connected")
    return TradingDaemon(_settings(mode), db, clock=WallClock(), gate=_no_gate)


async def _no_gate() -> None:
    return None


def test_paper_and_live_run_the_same_daemon() -> None:
    paper, live = _daemon("paper"), _daemon("live")
    assert type(paper) is type(live)
    assert paper.cfg.model_dump(exclude={"environment"}) == live.cfg.model_dump(
        exclude={"environment"}
    )
    assert paper.strategies is live.strategies  # same strategy factory and parameters
    assert [type(s) for s in paper.strategies()] == [type(s) for s in live.strategies()]
    assert (paper.mode, live.mode) == ("paper", "live")


def test_only_the_order_broker_differs() -> None:
    _daemon("paper")._check_order_broker()
    with pytest.raises(DayRefused, match="no live order broker before M6"):
        _daemon("live")._check_order_broker()


def test_the_daemon_refuses_backtest_mode() -> None:
    db = create_engine("postgresql+psycopg://u:p@localhost/never_connected")
    s = load_settings("backtest", CONFIG_DIR, environ=ENV)
    with pytest.raises(ValueError, match="paper or live"):
        TradingDaemon(s, db, clock=WallClock(), gate=_no_gate)


def _mentions_mode(node: ast.expr) -> bool:
    text = ast.unparse(node).lower()
    return "mode" in text or "environment" in text or "env" in text.split(".")


def _single_mode_literal(node: ast.expr) -> bool:
    """A comparator naming one of paper/live but not both."""
    if isinstance(node, ast.Constant) and node.value in MODES:
        return True
    if isinstance(node, ast.Tuple | ast.List | ast.Set):
        values = {e.value for e in node.elts if isinstance(e, ast.Constant)}
        return len(values & MODES) == 1
    return False


class _Branches(ast.NodeVisitor):
    """Comparisons of a mode or environment with "paper" or "live" alone, by innermost
    function."""

    def __init__(self, rel: str) -> None:
        self.rel = rel
        self.stack = ["<module>"]
        self.found: list[tuple[str, str, int]] = []

    def _function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    visit_FunctionDef = _function
    visit_AsyncFunctionDef = _function

    def visit_Compare(self, node: ast.Compare) -> None:
        sides = [node.left, *node.comparators]
        if any(_mentions_mode(s) for s in sides) and any(_single_mode_literal(s) for s in sides):
            self.found.append((self.rel, self.stack[-1], node.lineno))
        self.generic_visit(node)


def _mode_branches() -> list[tuple[str, str, int]]:
    found: list[tuple[str, str, int]] = []
    for path in sorted(SRC.rglob("*.py")):
        visitor = _Branches(path.relative_to(SRC).as_posix())
        visitor.visit(ast.parse(path.read_text(encoding="utf-8")))
        found.extend(visitor.found)
    return found


def test_the_branch_finder_sees_a_paper_shortcut() -> None:
    tree = ast.parse("def f(mode):\n    if mode == 'paper':\n        return 1\n")
    visitor = _Branches("x.py")
    visitor.visit(tree)
    assert visitor.found == [("x.py", "f", 2)]
    tree = ast.parse("def g(run_mode):\n    return run_mode in ('paper', 'live')\n")
    visitor = _Branches("y.py")
    visitor.visit(tree)
    assert visitor.found == []


def test_no_paper_only_or_live_only_branches() -> None:
    """Paper-only shortcuts drift from live. New branches on the mode need Raj's decision."""
    unexpected = [b for b in _mode_branches() if (b[0], b[1]) not in ALLOWED_MODE_BRANCHES]
    assert unexpected == [], f"branches on paper/live mode: {unexpected}"
