# ADR-001: Modular monolith: engine and API as two processes from one codebase

- Status: Accepted (7 Dec 2026)
- Source: AlgoT architecture v2.1, section 12; v2.1.1 approval addendum

## Context

AlgoT has one operator, about Rs 1 lakh of capital, about 200 instruments and at most a few dozen orders a day. The directive asked for separate services and event-driven messaging.

## Decision

One Python codebase with module boundaries (enforced by import-linter in CI). Two long-running processes share PostgreSQL: the engine owns everything that touches money; the operator API is read-mostly and talks to the engine only through the commands table.

## Alternatives rejected

Microservices with a message broker (network hops and distributed state in the order path, no scaling need); a single script (operator access shares the trading failure domain, hard to test).

## Consequences

The order path stays in one process and one transaction. An API crash cannot affect trading. Module discipline depends on import rules and review instead of network boundaries.
