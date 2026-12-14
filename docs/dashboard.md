# Dashboard (ADR-0024)

A read-only page for the day. It never writes and has no buttons: kill, pause and flatten stay
in Telegram and `algot ops`. It runs as its own process, so stopping it cannot affect trading.

```bash
uv run algot dashboard serve --env paper                 # http://127.0.0.1:8080
# from your machine: ssh -L 8080:127.0.0.1:8080 <server>, then open http://127.0.0.1:8080
# /?day=2026-12-14 shows another day; /api/snapshot returns the same data as JSON
```

It refuses to bind to `0.0.0.0` or `::`. Bind to the Tailscale address to reach it over
Tailscale. Network position is the only authentication in v1.

## Database access

Set `ALGOT_DATABASE_URL` to a login user that has been granted `algot_dashboard` (migration
0006): SELECT on everything except `broker_sessions`, and read-only transactions. Create it at
deploy time, for example:

```sql
CREATE ROLE dashboard LOGIN PASSWORD '...' IN ROLE algot_dashboard;  -- type the password yourself
```

## Sections

| Section | Source |
|---|---|
| Today | `trading_calendar`, `runs`, `SESSION_START` / `SESSION_END` events |
| Kite login | latest `BROKER_LOGIN` event (source, expiry; never the token) |
| P&L and venture stop | `daily_ledger`, `running_costs`, `capital.venture_stop_inr` |
| Universe and exclusions | `UNIVERSE_EXCLUSIONS` event, `universe_snapshots`, `universe_members` |
| Positions and orders | `positions`, `orders` for the day |
| Incidents, alerts, reconciliation | `events` (other than routine ones), `alerts_outbox`, `reconciliations` |
| Data and recording health | `candles_1m` for the day (5 s timeout), `compliance_coverage` |

Each section loads on its own: if one fails it shows "unavailable" and the rest still render.
"Venture stop used" is running costs minus the cumulative estimated net P&L, floored at zero.

## Not yet (PR 3)

Disk space, the static end-of-day export for when the server is off, and the compose service.
