# ADR-005: In-process bounded FIFO event queue plus transactional outbox; NOTIFY plus polling for commands

- Status: Accepted (7 Dec 2026)
- Source: AlgoT architecture v2.1, section 12; v2.1.1 approval addendum

## Context

Modules inside the engine need ordered events; alerts must not block trading; the API must signal the engine.

## Decision

One bounded asyncio FIFO queue (default 10,000) feeds handlers in order; overflow halts entries. Alerts commit to alerts_outbox with their cause and a worker sends them. The API writes a commands row and NOTIFY; the engine also polls every second.

## Alternatives rejected

An external message broker.

## Consequences

No cross-process messaging beyond commands, which the database handles. Built in M4.
