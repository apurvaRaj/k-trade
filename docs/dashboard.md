# Dashboard (ADR-0024)

Status (14 Dec 2026): v1 is built and merged (PRs 42, 45, 46) but **not deployed**. Deploy it after Monday 14 Dec's close with the rest of `main`, following deploy.md; create the `dashboard` login first (below).

A read-only page for the day. It never writes and has no buttons: kill, pause and flatten stay
in Telegram and `algot ops`. It runs as its own process, so stopping it cannot affect trading.

```bash
uv run algot dashboard serve --env paper                 # http://127.0.0.1:8080
# from your machine: ssh -L 8080:127.0.0.1:8080 <server>, then open http://127.0.0.1:8080
# /?day=2026-12-14 shows another day; /api/snapshot returns the same data as JSON
```

It refuses to bind to `0.0.0.0` or `::`. From the internet it is reached only through nginx on
the host, with TLS and a login (ADR-0027, "Over the internet" below); the app itself has no
login, so never publish port 8080.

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
| Traded stocks: one-minute charts | `orders` (stocks with an order that day, first 12), `candles_1m` (live bars, history fills gaps), `executions`, `positions`, working exit orders |
| Incidents, alerts, reconciliation | `events` (other than routine ones), `alerts_outbox`, `reconciliations` |
| Data and recording health | `candles_1m` for the day (5 s timeout), `compliance_coverage` |

The chart section draws closed one-minute bars as candlesticks with the running VWAP, fill
triangles (up buy, down sell), the entry line and any working exit order, as inline SVG, so a
chart trails the market by about a minute. It is not tick by tick: that would need the engine to
publish ticks, which is a separate change. Open positions are listed first. It stays inside
ADR-0024 (database reads only, no script that fetches).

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

## Over the internet (ADR-0027)

`https://<name>.duckdns.org/` in any browser, with user `raj` and the password the installer
sent to Raj's Telegram chat. Only while the server runs.

**Raj, once, in the browser:**

1. DuckDNS (<https://www.duckdns.org>, sign in with Google or GitHub): create a subdomain, for
   example `algot-raj`, and set its IP to the server's Elastic IP (EC2 console, the instance's
   "Elastic IP addresses"). No token goes on the server.
2. AWS console, EC2, Security groups, the instance's group, Inbound rules: add HTTP (80) and
   HTTPS (443) from `0.0.0.0/0` and `::/0`. Leave every other rule as it is.

**Then, after a close, on the server** (Claude or Raj), with the dashboard container running:

```bash
cd ~/k-trade && git pull --ff-only
sudo deploy/nginx/install.sh algot-raj.duckdns.org
```

It installs nginx, certbot, fail2ban and htpasswd; gets the Let's Encrypt certificate over port
80 (no e-mail registered); creates the login with a random password, kept in
`/srv/algot/dashboard-web-password` (root only) and sent once to Raj's Telegram chat (save it,
delete the message); turns on HTTPS with GET and HEAD only, a rate limit and security headers;
enables fail2ban (five wrong passwords block the address for a day); and checks the page answers
401 without the login. Re-running it is safe; `--new-password` replaces the password.

- Renewal: certbot's own timer, twice a day while the server runs; it reloads nginx.
- Blocked yourself? `sudo fail2ban-client set nginx-http-auth unbanip <your IP>`.
- Undo: `sudo rm /etc/nginx/sites-enabled/algot-dashboard-*; sudo systemctl reload nginx`, then
  remove the two inbound rules.
- Before M6 (real orders), review whether this public port stays (ADR-0027).
