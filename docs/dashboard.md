# Dashboard (ADR-0024)

Status (14 Dec 2026): v1 is built and merged (PRs 42, 45, 46) but **not deployed**. Deploy it after Monday 14 Dec's close with the rest of `main`, following deploy.md; create the `dashboard` login first (below).

A read-only page for the day. It never writes and has no buttons: kill, pause and flatten stay
in Telegram and `algot ops`. It runs as its own process, so stopping it cannot affect trading.

```bash
uv run algot dashboard serve --env paper                 # http://127.0.0.1:8080
# from your machine: ssh -L 8080:127.0.0.1:8080 <server>, then open http://127.0.0.1:8080
# /?day=2026-12-14 shows another day; /api/snapshot returns the same data as JSON
```

It refuses to bind to `0.0.0.0` or `::`. Bind to the Tailscale address to reach it over
Tailscale. Network position is the only authentication in v1.

## Look and interactions

Dark operations console with light glass surfaces (translucent cards, a fine edge highlight,
opaque data tables for legibility; text meets WCAG AA on every surface). A section rail on the
left (a scrolling top bar on tablets and phones) with a dot on any section that needs a look;
a top bar with the day, previous and next day links, the generation time and a read-only chip.

- **Overview:** a system-health band (nine checks restated from the sections, each linking to
  its section, with one headline verdict), the venture-stop runway (headroom, used share against
  the 50% and 80% marks, how it is computed), and today's counts.
- **Session timeline:** market hours, engine runs, Kite login, universe build, positions as
  spans, orders and events on one axis, with a key and a text description of every mark.
- **Sections:** positions and orders (fill bars), Kite login (token life used) and session,
  P&L by day as a bar chart plus the full ledger, incidents (events filter), universe
  (members against exclusions, reasons by count), data and recording health, disk.

Every figure in a chart or tile is also in a table or list on the page. Badge colours
(`ui.tone`) and bar thresholds (venture stop amber at 50% used, red at 80%; disk amber at 75%,
red at 90%; token life amber at 75%) are visual only, not system limits. States are shown with
shapes and words as well as colour. Wide tables scroll sideways inside their card, with an edge
shade showing there is more; on phones positions, events and compliance rows become cards.

**JavaScript is optional progressive enhancement.** One small inline script adds column sort,
the events and members filter, the "x min ago" counter, the current section in the rail, the
`[` / `]` keys for the previous and next day, `/` to filter, and an opt-in "Auto-refresh 60 s"
switch that reloads the same GET URL (its on/off state is the only thing kept in
`localStorage`). It never fetches, never evaluates text and never writes HTML from data. With
JavaScript off the page shows every value and stays fully usable. There are no buttons or forms
that act on trading, no external fonts, scripts, images or icons (system fonts, inline SVG), and
motion is limited to short hover and state transitions, switched off under
`prefers-reduced-motion`. The static export leaves out the day links and auto-refresh and says
it is a snapshot.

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

## Disk

The page shows free space for each `--disk-path` (default `/`) on the machine running it.
Inside the container that is the host's disk.

## When the server is off (static export)

```bash
uv run algot dashboard export --env paper --out /srv/algot/dashboard --days 10
```

Writes `index.html` and one `YYYY-MM-DD.html` per recent trading day, from the same queries.
Run it after the close (for example from the end-of-day routine) and copy the folder to S3 or
your laptop; open the files from disk. Nothing in the export needs the server. Not scheduled
yet: add it to the deploy timers once you want it.

## Running it in Docker

```bash
# once, in psql as the database owner: create the login (type the password yourself)
#   CREATE ROLE dashboard LOGIN PASSWORD '...' IN ROLE algot_dashboard;
sudo ALGOT_DASHBOARD_DB_PASSWORD=... docker compose -f deploy/docker-compose.yml \
  --profile dashboard up -d --build dashboard
ssh -L 8080:127.0.0.1:8080 <server>      # then open http://127.0.0.1:8080
```

The `dashboard` service uses host networking so it listens on the server's loopback only,
runs with a read-only filesystem, no capabilities and 256 MB, and has no Kite key, token or
engine credentials. It is off unless you pass `--profile dashboard`.
