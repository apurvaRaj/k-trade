# ADR-006: Deterministic client order ids; UNKNOWN treated as a live order; entries never re-submitted

- Status: Accepted (7 Dec 2026)
- Source: AlgoT architecture v2.1, section 12; v2.1.1 approval addendum

## Context

Kite has no idempotency key and its order book can lag after a timeout.

## Decision

Entry ids hash strategy version, instrument, signal bar time and leg; later orders hash position, leg and an increasing exit sequence. UNKNOWN counts as live exposure and is searched by tag; an UNKNOWN entry is never re-submitted. Unique constraints on client_order_id, broker_order_id, (position_id, leg, exit_seq) and broker_trade_id exist from M1.

## Alternatives rejected

Retry after a few empty lookups; rely on broker idempotency.

## Consequences

A missed trade is cheap; a double position is not.
