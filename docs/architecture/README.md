# Architecture

The approved baseline is two documents, read together; the addendum wins where they differ:

- [AlgoT System Architecture Proposal v2.1](https://claude.ai/artifact/5zG22LL5HJtiYeuFeE39Gz)
- [AlgoT v2.1.1 Approval Addendum](https://claude.ai/artifact/L5azDigSwwUhsy67QofVhf)

Both were approved by Raj on 7 Dec 2026. Later changes go through [ADRs](../adr/README.md),
not rewrites. Progress is in [checklist.md](checklist.md); requirement coverage is in
[traceability.md](traceability.md).

## What exists (M1 to M4c)

| Area | Where | Notes |
|---|---|---|
| Package layout | `src/algot/` | Section 5 layout. Packages for later milestones hold only a docstring so module-boundary contracts apply from day one. |
| Config | `config/*.yaml`, `src/algot/settings.py` | base -> environment file -> `ALGOT_*` secrets. Hard ceilings in code. Live needs `--confirm-live`. |
| Logging | `src/algot/observability/logging.py` | JSON lines; run, correlation and client order ids from context; redaction of secrets in messages, extras and tracebacks. |
| Clock | `src/algot/clock/` | `Clock` protocol, `WallClock`, `SimClock` (NFR-10). |
| Schema | `src/algot/persistence/models.py`, `migrations/versions/0001_initial_schema.py` | 23 tables of section 4 and addendum section 4 after M1; 31 after migrations 0002 to 0005 (market data, compliance evidence, order modification counter); 0006 adds the read-only `algot_dashboard` role (ADR-0024). |
| Single engine | `src/algot/engine/lock.py`, `src/algot/engine/app.py` | Advisory lock, watchdog, `before_order_call()` gate, exit codes. |
| CLI | `src/algot/cli.py` | `algot config validate`, `algot engine`, `algot data ...` (M2). |
| Market data (M2) | `src/algot/marketdata/`, `src/algot/broker/{marketdata,kite,fixtures}.py`, `migrations/versions/0002_market_data.py` | Calendar, instruments, F&O membership, corporate actions, historical ingestion with provenance, tick-to-bar builder, live recorder, end-of-day repair, completeness report. Details: [../marketdata.md](../marketdata.md). |
| OMS and paper engine (M4) | `src/algot/oms/`, `src/algot/engine/{daily,session,commands,ops_cli,paper_cli}.py`, `src/algot/broker/`, `src/algot/alerts/` | Order state, deterministic ids, paper broker, scheduled daily session, breakers, reconciliation, operator commands. Details: [../oms.md](../oms.md), ADR-0021 to 0023. |
| Compliance (M3) | `src/algot/marketdata/` compliance loaders, `migrations/versions/0004_compliance_evidence.py` | Ban list, price bands, ASM/GSM from the NSE archive; fail closed. [../compliance.md](../compliance.md). |
| Deployment | `deploy/` | Dockerfile, Compose, `preopen.sh`, systemd units. [../deploy.md](../deploy.md). |
| CI | `.github/workflows/ci.yml` | ruff (incl. bandit rules), mypy --strict, import-linter, traceability, pip-audit, tests on PostgreSQL 16 with 90% coverage gate, gitleaks, image build. |

## Schema notes

Database rules that the code relies on are enforced in PostgreSQL itself, so a bug in later
code cannot break them:

| Rule | Mechanism |
|---|---|
| Idempotency | Unique `orders.client_order_id`, `orders.broker_order_id`, `orders (position_id, leg, exit_seq)`, `executions.broker_trade_id`, `signals (run_id, strategy_version, instrument_token, bar_ts)` |
| Limit orders only | `order_type IN ('LIMIT','SL')`; SL needs a trigger price; product MIS, variety regular, validity DAY |
| Kite tag | `^[ST][A-Z2-7]{1,19}$`; prefix T only for `broker_test` runs (trigger) and the TEST leg |
| Signed executions | `signed_qty <> 0`, sign matches the order's BUY/SELL (trigger) |
| Audit | `order_events`, `events`: UPDATE, DELETE and TRUNCATE refused (trigger); DELETE allowed only with `SET LOCAL algot.allow_prune = 'on'` for the retention job |
| Config versions | UPDATE refused; DELETE blocked by foreign keys once used |
| Holdout | Partial unique index: one `holdout_used` run per strategy family |
| Membership | No overlapping periods per instrument (and index), and per symbol for F&O membership, `btree_gist` exclusion constraints |
| Candles | Monthly range partitions via `algot_create_candle_partition(date)`; no default partition, so a missing partition fails loudly; volume and unattributed volume never negative |
| Optimistic locking | `version` column on `orders` and `positions` (SQLAlchemy version counter) |
| Roles | `algot_engine` (read/write, but no UPDATE/DELETE on audit tables or `config_versions`), `algot_api` (read, insert into `commands` only), `algot_backup` (read only). NOLOGIN group roles; deploy creates login users and grants membership. The migration user needs CREATEROLE. |

New tables in later migrations must add their own grants; default privileges are not used so
that every grant is visible in a migration.

## Implementation choices within the architecture

- Integration tests use a PostgreSQL service container in CI and `ALGOT_TEST_DATABASE_URL`
  locally, instead of Testcontainers. Same real PostgreSQL, one dependency fewer. With
  `ALGOT_REQUIRE_DB=1` (set in CI) missing database tests fail instead of skipping.
- bandit runs as ruff's `S` rule set rather than a separate tool.
- Candle primary key is `(instrument_token, source, ts)`, so live and `kite_hist` bars are
  kept side by side as section 3 requires (the ER diagram showed only token and ts).
- Monthly partition bounds are UTC months; NSE sessions (03:45 to 10:00 UTC) never cross them.
- The engine checks the schema is at the migration head after taking the lock and refuses to
  start otherwise (exit code 6).

## Engine exit codes

| Code | Meaning |
|---|---|
| 0 | Stopped on request (SIGTERM or SIGINT) |
| 2 | Config error |
| 3 | Another engine holds the lock |
| 4 | Lock lost while running: nothing further placed |
| 5 | Database unreachable or failed |
| 6 | Schema not at the migration head |
| 7 | The trading service (paper session scheduler) failed; a restart resumes the day's run (ADR-0023) |
