# Architecture decision records

Accepted with the v2.1 proposal and v2.1.1 addendum, approved by Raj on 7 Dec 2026. Later architectural changes are new ADRs; an accepted ADR is superseded, never edited in substance.

| ADR | Decision |
|---|---|
| [0001](0001-modular-monolith.md) | Modular monolith: engine and API as two processes from one codebase |
| [0002](0002-python-stack.md) | Python 3.12, asyncio, FastAPI, Pydantic v2, SQLAlchemy 2 |
| [0003](0003-postgresql-only.md) | PostgreSQL as the only store, with an append-only event log beside current-state tables |
| [0004](0004-plain-postgres-partitions.md) | Plain PostgreSQL with monthly partitions for candles |
| [0005](0005-in-process-queue-outbox.md) | In-process bounded FIFO event queue plus transactional outbox; NOTIFY plus polling for commands |
| [0006](0006-order-identity-unknown.md) | Deterministic client order ids; UNKNOWN treated as a live order; entries never re-submitted |
| [0007](0007-limit-orders-only.md) | Limit orders only; protective SL with limit price; no market orders |
| [0008](0008-one-code-path.md) | One strategy, risk and OMS code path for backtest, paper and live |
| [0009](0009-no-runtime-llm.md) | No LLM in the runtime |
| [0010](0010-single-vps.md) | Single Mumbai VPS, Docker Compose, systemd, Tailscale, no public ports |
| [0011](0011-telegram-cli.md) | Telegram plus CLI as the operator interface in v1 |
| [0012](0012-manual-kite-login.md) | Manual daily Kite login through the operator API callback |
| [0013](0013-order-state-four-fields.md) | Order state as four fields |
| [0014](0014-exit-by-modifying-stop.md) | One exit-side order per position; exits by modifying the protective stop |
| [0015](0015-advisory-lock-single-engine.md) | Single engine via PostgreSQL advisory lock; the PENDING_SUBMIT order row is the risk reservation |
| [0016](0016-kite-adjusted-history.md) | Kite history stored as delivered; download date recorded per instrument; whole history re-pulled after a later split or bonus (M2) |
| [0017](0017-fo-membership-by-company-symbol.md) | Point-in-time F&O membership keyed by the company's latest NSE symbol (NSE symbol-change list); delisted members kept with no token (M2) |
| [0018](0018-research-results-as-files.md) | Research results as files referenced from `runs`; floats in the decision path, tick-exact order prices (M3) |
| [0019](0019-compliance-evidence-fails-closed.md) | Compliance evidence (F&O ban, ASM/GSM, price bands) with provenance; missing evidence fails closed (M3) |
| [0020](0020-cli-kite-login-for-data-jobs.md) | Daily Kite login from the command line for market-data jobs, until the ADR-0012 callback exists (M4) |
| [0021](0021-paper-broker.md) | Paper trading through a PaperBroker behind the broker order interface; no Kite order adapter in M4; raw ticks not stored in paper (M4) |
| [0022](0022-modification-cap.md) | Kite's 25-modification cap: count when sent, replace the stop at a soft cap of 20, one live exit-side order per position (M4) |
| [0023](0023-scheduled-paper-engine.md) | Scheduled daily paper session in the engine; operator commands via `commands`; breakers; reconciliation at start-up, every minute and end of day; restart rebuilds the paper exchange from the database; rate limiter (M4) |
| [0024](0024-read-only-dashboard.md) | Read-only dashboard as a separate process with its own SELECT-only database role; no control actions; no public port; static history export (supersedes the console deferral in ADR-0011) |
| [0025](0025-offsite-backups-and-host-alerts.md) | Off-server backups in S3 Mumbai with an instance role that cannot delete; host watchdog and systemd failure alerts by Telegram; Telegram commands limited to kill, flatten, pause and status (amends ADR-0010, ADR-0011) |
| [0026](0026-telegram-kite-login.md) | Daily Kite login from the phone: Telegram link, manual login on Zerodha's page, the redirect address sent back to the bot and exchanged in the jobs container (amends ADR-0020, ADR-0025; keeps ADR-0012) |
| [0027](0027-dashboard-over-the-internet.md) | Dashboard over the internet: DuckDNS name, host nginx with Let's Encrypt, basic auth, GET only, rate limit and fail2ban; ports 80 and 443 open (amends ADR-0024, ADR-0010 for the dashboard) |
| [0028](0028-telegram-server-start-stop.md) | Start and stop the EC2 server from Telegram: `/stopserver` on the engine's bot (refused with an open position; market hours, backups and jobs runs need `force`) through the instance role; `/startserver` on a second bot through a Lambda function URL that can only start this instance (amends ADR-0025) |
