# Implementation checklist

Updated with each pull request. Current status and next steps: [../HANDOVER.md](../HANDOVER.md). Milestones from architecture v2.1 section 10 as amended by
the addendum.

| Milestone | Status | Notes |
|---|---|---|
| M0 Research spec and freeze | Done: v1.0 frozen, signed off 7 Dec 2026; v1.1 (closing auction) and v1.2 (previous session's F&O list) approved 13 Dec 2026; v1.3 (gap-and-go, previous-day breakout) approved 18 Dec 2026 | [../research/m0-research-spec-v1.3.md](../research/m0-research-spec-v1.3.md) |
| M1 Foundation | Done: merged 7 Dec 2026, CI green | See below |
| M2 Market data | Built and merged; full Kite backfill loaded on the VPS (13 Dec); gate items still open (recorded sessions, adjustment spot check, completeness report) | See [../marketdata.md](../marketdata.md) |
| M3 Research and backtest | Engine and compliance loaders merged (ASM/GSM from NSE archive, PR #31); real-data runs wait for historical compliance evidence | See [../backtest.md](../backtest.md) |
| M4 Trading engine (paper) | In progress: M4a, M4b and M4c built; some M4 rows still `planned` (see oms.md) | [oms.md](../oms.md) |
| M5 Production readiness | Not started | Includes Zerodha written confirmations for live trading (unless Raj drops them; see HANDOVER) |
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
- [x] CI green on GitHub (confirmed on the pull request)

## M4 Trading engine (paper)

Gate: the engine trades on live or replayed prices with the paper broker; every M4
traceability row is `tested`.

- [x] M4a: broker order interface and paper broker (ADR-0021)
- [x] M4a: OMS order state, deterministic ids, intent before call, UNKNOWN handling
- [x] M4a: stop resizing on partial fills, exits by modifying the stop, flatten order
- [x] M4a: modification cap and one live exit-side order per position (ADR-0022, migration 0005)
- [x] M4a: runtime pre-trade risk with working and UNKNOWN orders, hard ceilings re-checked
- [x] M4a: venture-stop latch and daily ledger
- [x] M4b: trading session, target/time/flatten exits with the ladder, day-end escalation, session close from the calendar, `algot paper replay`
- [x] M4c: live feed in the engine (scheduled daily session, restart resume), breakers, kill switch via `commands` and `algot ops`, alerts sender, reconciliation, rate limiter (ADR-0023)
- [ ] M4 rows still `planned`: FR-02 (universe), FR-06/FR-07 (many signals on one bar), FR-08 (late fill after cancel), NFR-03 (latency replay), NFR-09 (correlation id), A-ONE-EXIT-ORDER (stop fills during a target modify)

## Carried forward

- M2: create candle partitions before backfill (`algot_create_candle_partition`).
- M4: decide the write path for the Kite login callback (the API role may insert only into
  `commands`; see ADR-0012). The venture-stop latch (M4a) and start-up reconciliation (M4c)
  are built.
- M5: login users for the three group roles; WAL archiving and restore test.
