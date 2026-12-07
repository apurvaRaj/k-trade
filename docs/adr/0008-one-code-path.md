# ADR-008: One strategy, risk and OMS code path for backtest, paper and live

- Status: Accepted (7 Dec 2026)
- Source: AlgoT architecture v2.1, section 12; v2.1.1 approval addendum

## Context

Separate backtest engines drift from what trades.

## Decision

Only the clock and the broker adapter are swapped by dependency injection. The Clock protocol, WallClock and SimClock exist from M1.

## Alternatives rejected

A separate backtest engine.

## Consequences

What is tested is what trades. Strategy and risk may not import the broker or the database (import-linter).
