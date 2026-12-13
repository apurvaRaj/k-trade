# ADR-024: Read-only dashboard, separate process and database role

- Status: Accepted for review (13 Dec 2026)
- Supersedes: the "web console deferred" part of ADR-0011 (Telegram plus CLI stays the only
  way to control the system)
- Source: Raj's request of 13 Dec 2026 for a dashboard; plan in the project thread

## Context

ADR-0011 deferred a web console. With the paper engine (M4) merged, Raj wants to see the
day: status, universe and exclusions, positions, orders and fills, P&L, incidents, data
health, disk and Kite login state. The server runs only on weekdays about 08:30-17:00 IST.

## Decision

1. **Read only, no control.** The dashboard has GET pages only. Kill, pause, flatten and
   every other command stay in Telegram and the CLI (ADR-0011, ADR-0023). It writes nothing.
2. **Separate process and container** (`algot dashboard`, a small FastAPI app and one static
   page, no JavaScript build). It can be stopped or crash without touching the engine, and
   the engine never imports or waits for it.
3. **Own database role `algot_dashboard`** (migration 0006): SELECT only, and no access to
   `broker_sessions` (the encrypted token).
   Sessions run with `default_transaction_read_only = on`.
4. **No public port.** Bound to 127.0.0.1 or the Tailscale address; reached by SSH tunnel or
   Tailscale. Network position is the only authentication in v1 (consistent with ADR-0010).
5. **Same code path for paper and live** (ADR-0008): queries filter on `run_mode`, never
   branch on it. Audit sources are the existing tables and events (universe snapshots,
   UNIVERSE_EXCLUSIONS, BROKER_LOGIN, daily_ledger, orders, executions, events,
   alerts_outbox, reconciliations, candles and compliance coverage).
6. **History while the server is off.** `algot dashboard export` writes a static HTML and
   CSV snapshot of the last N days, for opening without the server.

## Alternatives rejected

React app with its own login (heavy, more attack surface); Grafana (new service and
credentials); exposing the page publicly.

## Consequences

One more small container and role. The page needs no secrets. Anything it shows is already
in the database.
