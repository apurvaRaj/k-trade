# ADR-007: Limit orders only; protective SL with limit price; no market orders

- Status: Accepted (7 Dec 2026)
- Source: AlgoT architecture v2.1, section 12; v2.1.1 approval addendum

## Context

Price control and the retail algo framework both favour limit orders.

## Decision

Order types are LIMIT and SL (stop with limit price). MARKET and SL-M are not representable: the orders table has a CHECK constraint and the broker request type (M3/M4) has no such value. Exits use marketable limits with the addendum's side-aware price ladder.

## Alternatives rejected

Market or SL-M orders.

## Consequences

Gap risk remains and is handled by the exit ladder and escalation (risk R-07, accepted).
