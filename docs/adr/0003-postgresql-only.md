# ADR-003: PostgreSQL as the only store, with an append-only event log beside current-state tables

- Status: Accepted (7 Dec 2026)
- Source: AlgoT architecture v2.1, section 12; v2.1.1 approval addendum

## Context

The system needs an audit trail, crash recovery and reproducible research, at a size one person can back up and restore.

## Decision

PostgreSQL 16 holds all state: current-state tables for fast reads plus append-only order_events and events. Append-only is enforced by triggers and by role grants. No Redis, Kafka or CSV persistence.

## Alternatives rejected

Full event sourcing; Redis or Kafka for events; CSV or Parquet as primary data.

## Consequences

One store to back up and restore. Any order's state can be rebuilt from its events. Retention deletes need an explicit per-transaction setting (algot.allow_prune).
