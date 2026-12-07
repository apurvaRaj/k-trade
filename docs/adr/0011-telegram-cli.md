# ADR-011: Telegram plus CLI as the operator interface in v1

- Status: Accepted (7 Dec 2026)
- Source: AlgoT architecture v2.1, section 12; v2.1.1 approval addendum

## Context

A web console costs weeks before any strategy is proven.

## Decision

Telegram (long polling, Raj's chat id only) and a CLI. The ops console is deferred to M8 and would use the same API.

## Alternatives rejected

A full React dashboard with auth from day one.

## Consequences

Faster path to research and paper trading.
