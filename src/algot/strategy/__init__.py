"""Strategy protocol and versioned strategies (M0 research spec v1.0).

Strategies see closed bars and per-day context only, return entry proposals, and never see
money, quantities or the broker (architecture v2.1, ADR-0008). The same classes run in the
backtester now and in the engine from M4.
"""
