# ADR-015: Single engine via PostgreSQL advisory lock; the PENDING_SUBMIT order row is the risk reservation

- Status: Accepted (7 Dec 2026)
- Source: AlgoT architecture v2.1, section 12; v2.1.1 approval addendum

## Context

Two engines on one account could double every order. Risk checks must not pass two signals on stale exposure.

## Decision

The engine takes pg_try_advisory_lock on a dedicated autocommit connection at start-up and refuses to run without it. A watchdog checks the lock every second, and EngineApp.before_order_call() checks it before every broker call. On loss the engine places nothing further, writes the result of any call already in flight, and exits (code 4) for a clean systemd restart. The lock is released by the server if the process or connection dies. The order row written with the risk approval is the reservation.

## Alternatives rejected

A lease table with fencing tokens; a separate reservation table.

## Consequences

Same guarantees at this scale with no extra tables: database and engine share one host, so there is no partition to fence. Failure-injection tests: second engine, connection killed idle and mid-order, SIGKILL.
