# Implementation checklist

Updated with each pull request. Milestones from architecture v2.1 section 10 as amended by
the addendum.

| Milestone | Status | Notes |
|---|---|---|
| M0 Research spec and freeze | In progress (separate thread) | No backtest code before sign-off |
| M1 Foundation | In review | See below |
| M2 Market data | Not started | |
| M3 Research and backtest | Engine in review; real-data runs wait for Kite keys | See [../backtest.md](../backtest.md) |
| M4 Trading engine (paper) | Not started | |
| M5 Production readiness | Not started | Includes Zerodha written confirmations |
| M6 Paper trading and broker execution acceptance | Not started | No live orders before M5 |
| M7 Small live | Not started | |
| M8 Ops console (if approved) | Not started | |

## M1 Foundation

Gate: CI green; engine skeleton boots, takes the lock, connects to the database and shuts
down cleanly.

- [x] Repository and package layout (section 5)
- [x] Python 3.12 with uv and a locked dependency set
- [x] Layered config with validation, hard ceilings, secrets only from the environment
- [x] JSON logging with correlation ids and secret redaction
- [x] Injected clock
- [x] PostgreSQL schema (23 tables) and Alembic migration 0001 with triggers and roles
- [x] Advisory-lock single-engine guard with failure-injection tests
- [x] Engine skeleton and CLI
- [x] CI: format, lint, types, import rules, traceability, dependency audit, tests with
      coverage gate, secret scan, image build
- [x] Docker Compose for development
- [x] ADRs 0001 to 0015
- [x] Requirements traceability matrix and its CI check
- [ ] CI green on GitHub (confirmed on the pull request)

## Carried forward

- M2: create candle partitions before backfill (`algot_create_candle_partition`).
- M4: decide the write path for the Kite login callback (the API role may insert only into
  `commands`; see ADR-0012); add the venture-stop latch and engine start-up reconciliation.
- M5: login users for the three group roles; WAL archiving and restore test.
