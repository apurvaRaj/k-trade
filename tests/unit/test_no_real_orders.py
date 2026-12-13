"""Hard rule: nothing in M4 can send a real order to Kite (CLAUDE.md rule 1, ADR-0021).

Static guards over the source tree, so a later change that adds an order path fails CI
until it is a deliberate, reviewed M6 change (with this test updated in the same PR).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from algot.broker.paper import PaperBroker
from algot.broker.ratelimit import RateLimitedBroker

SRC = Path(__file__).resolve().parents[2] / "src" / "algot"
# Kite order endpoints: /orders/{variety}, /orders/{variety}/{id}, GTT, basket margins.
ORDER_ENDPOINT = re.compile(
    r"""["'/]orders?(/|["'])|/gtt\b|place_order|modify_order|cancel_order"""
)
NETWORK_MODULES = {"httpx", "requests", "urllib", "websockets", "aiohttp", "socket", "kiteconnect"}


def _sources() -> list[Path]:
    return sorted(SRC.rglob("*.py"))


@pytest.mark.req("NFR-11")
def test_no_kite_order_endpoint_in_the_code() -> None:
    hits = []
    for path in _sources():
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            low = line.lower()
            if ("kite" in low or "api_root" in low) and ORDER_ENDPOINT.search(line):
                hits.append(f"{path.relative_to(SRC)}:{n}: {line.strip()}")
    assert hits == []
    kite = (SRC / "broker" / "kite.py").read_text(encoding="utf-8")
    # Kite REST calls are GETs (instruments, candles) and the login's token exchange.
    posts = re.findall(r"\.post\(\s*([^,)]+)", kite)
    assert posts == ['"/session/token"']
    assert ".put(" not in kite
    assert ".delete(" not in kite


def test_kiteconnect_sdk_is_never_imported() -> None:
    for path in _sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import | ast.ImportFrom):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
                mod = node.module if isinstance(node, ast.ImportFrom) else None
                for name in [*names, mod or ""]:
                    assert not name.startswith("kiteconnect"), f"{path}: imports {name}"


def test_order_brokers_have_no_network_code() -> None:
    """The paper broker and the rate limiter, the only OrderBroker implementations, import no
    network library."""
    for rel in ("broker/paper.py", "broker/ratelimit.py", "broker/orders.py"):
        tree = ast.parse((SRC / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots = {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                roots = {node.module.split(".")[0]}
            else:
                continue
            assert not roots & NETWORK_MODULES, f"{rel} imports {roots & NETWORK_MODULES}"


def test_the_engine_builds_only_the_paper_broker() -> None:
    """Every OrderManager the engine builds gets a PaperBroker (behind the rate limiter)."""
    for rel in ("engine/daily.py", "engine/replay.py"):
        text = (SRC / rel).read_text(encoding="utf-8")
        assert "PaperBroker(" in text
        assert "KiteOrder" not in text
    implementers = []  # classes with async place, modify and cancel
    for path in _sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            protocol = isinstance(node, ast.ClassDef) and any(
                getattr(b, "id", "") == "Protocol" for b in node.bases
            )
            if isinstance(node, ast.ClassDef) and not protocol:
                methods = {f.name for f in node.body if isinstance(f, ast.AsyncFunctionDef)}
                if {"place", "modify", "cancel"} <= methods:
                    implementers.append(node.name)
    assert sorted(implementers) == [PaperBroker.__name__, RateLimitedBroker.__name__]
