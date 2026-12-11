# ADR-004: Plain PostgreSQL with monthly partitions for candles

- Status: Accepted (7 Dec 2026)
- Source: AlgoT architecture v2.1, section 12; v2.1.1 approval addendum

## Context

About 180 instruments x 375 bars x 250 days is roughly 17 million candle rows a year.

## Decision

candles_1m is range-partitioned by month on ts. Partitions are created by algot_create_candle_partition(month); an insert with no partition fails loudly instead of landing in a default partition.

## Alternatives rejected

TimescaleDB, ClickHouse.

## Consequences

Fewer moving parts. The M2 backfill job must create partitions before loading. Revisit if tick storage is added.
