# Requirements traceability matrix

Current milestone: M1

Each requirement maps to the module that implements it, the invariant that must hold, the
automated test that proves it, and the milestone gate where it must be proven. Source:
architecture v2.1 section 1 (FR, NFR) and the v2.1.1 addendum sections 7 and 9 (rows with
`A-` ids).

`scripts/check_traceability.py` runs in CI and fails when:

- a row gated at or before the current milestone is still `planned`;
- a row marked `tested` has no test carrying `@pytest.mark.req("<Id>")`;
- a test references an id that is not in this table;
- an FR or NFR id from the SRS is missing.

Status values: `planned` (not built yet), `tested` (automated test referenced below),
`ci` (verified by a named CI job), `manual` (verified by a signed checklist or runbook).
A `planned` row may already have early tests (for example schema constraints); the row turns
`tested` when its gate's full test set exists. Update `Current milestone` when a gate passes.

## Functional requirements

| Id | Requirement | Module | Constraint or invariant | Automated test | Gate | Status |
|---|---|---|---|---|---|---|
| FR-01 | Instrument master and NSE calendar refreshed daily | marketdata.calendar, marketdata.instruments | Calendar matches NSE for the test year | `tests/unit/marketdata/test_calendar.py` (holidays, weekends, special, Muhurat, breaks, dated closing-auction close for F&O stocks); calendar and instrument sync in `tests/integration/test_marketdata_db.py` | M2 | tested |
| FR-02 | Daily tradable universe snapshot; point-in-time F&O membership | marketdata.fo_membership, marketdata.symbol_changes (M2), universe (M4) | No overlapping membership periods per token and per symbol (exclusion constraints); a day without bhavcopy evidence is never a member day; renames resolve to one company (ADR-0017) | Membership overlap (schema); bhavcopy parsing and periods (M2); universe rules (M4) | M2, M4 | planned |
| FR-03 | Ticks to validated 1-minute bars | marketdata.bars, marketdata.live, broker.kite | Volumes never negative; bar immutable after close; sum(volume + unattributed) conserves cumulative volume | `tests/unit/marketdata/test_bars.py` (five P1-02 cases plus property test), `test_live_feed.py` | M2 | tested |
| FR-04 | Historical 1-minute candles | marketdata.historical, broker.kite | Idempotent upsert by source; monthly partitions; download date per instrument and re-pull after a later split or bonus (ADR-0016) | Candle partition (schema); `tests/contract/test_market_data_contract.py`; ingestion and backfill in `tests/integration/test_marketdata_db.py` | M2 | tested |
| FR-05 | Versioned, deterministic strategies on closed bars | strategy | Closed bars only; no broker or database imports (import-linter) | Golden backtests `tests/unit/backtest/test_golden.py`; rules in `test_orb.py`, `test_vwap.py` | M3 | tested |
| FR-06 | Pre-trade risk validation before any order exists | risk | Exposure includes working and UNKNOWN orders | `tests/unit/oms/test_pretrade.py` (every rejection reason; working entries count); `tests/integration/test_oms_db.py` (exposure with PENDING_SUBMIT and UNKNOWN entries, M4a); many signals on one bar (M4b) | M4 | planned |
| FR-07 | Position sizing from risk, stop distance, exposure | risk | Exposure at or under the cap | `tests/unit/backtest/test_costs_sizing.py` (sizing); `tests/unit/oms/test_pretrade.py` (notional and gross caps, M4a); many signals on one bar (M4b) | M4 | planned |
| FR-08 | Limit entries; one protective stop per position; partial fills | oms, broker | One exit-side order per position | `tests/unit/oms/test_paper_broker.py` (partial fills, stop trigger, modify into limit); `tests/integration/test_oms_db.py` (stop resized on partial fills; exit modifies the stop; exit without a stop flattens, M4a); `tests/integration/test_paper_session.py` (target exit by modifying the stop, M4b); partial fill then cancel then late fill (M4c) | M4 | planned |
| FR-09 | Flat before MIS square-off | calendar, oms | Flatten from 15:10; critical alert at 15:15; next session blocked until resolved | `tests/integration/test_paper_session.py` `test_time_exit_and_flatten` (flatten from 15:10), `test_unfillable_position_escalates_and_blocks_the_next_session` (unfillable position: CRITICAL alert at 15:15, next session refuses entries); `test_session_plan_refuses_an_early_close` | M4 | tested |
| FR-10 | No duplicate orders across retries, restarts, reconnects | oms, broker.kite, persistence | Unique client_order_id, broker_order_id, (position, leg, exit_seq), broker_trade_id | Duplicate-id constraints (schema, M1); `tests/unit/oms/test_ids_state_positions.py` (deterministic tags); `tests/integration/test_oms_db.py` (lost place response, same signal again: one broker order; duplicate trade updates ignored, M4a); `tests/integration/test_ops_db.py` `test_restart_mid_submit_never_resubmits` and `tests/integration/test_paper_engine.py` `test_restart_mid_session_resumes_the_run` (M4c) | M4 | tested |
| FR-11 | Reconciliation at start-up, every minute, end of day | oms.reconcile, engine.daily | Any mismatch trips the breaker | `tests/integration/test_ops_db.py` (clean, resolved missed fill, unknown broker position, missing broker position); `tests/integration/test_paper_engine.py` `test_scheduled_day_on_the_live_feed` (start-up, every minute, end of day); broker_test mode in M6 | M4, M6 | tested |
| FR-12 | Kill switch from Telegram, CLI and API | engine.commands, engine.ops_cli, engine.session | Command row processed with an audit event | `tests/integration/test_paper_engine.py` `test_kill_exits_everything_and_blocks_the_next_session` (kill with an open position and a working entry; audit event; next session blocked until `unblock`), pause/resume/flatten, idle commands, `algot ops` CLI. CLI in M4; Telegram and API write the same rows in M5 | M4 | tested |
| FR-13 | Automatic breakers halt entries | risk.breakers, engine.session | Breaker trip is an event; entries blocked | `tests/unit/oms/test_ratelimit_breakers.py` (each breaker fired from its input; latching, following and operator-cleared); `tests/integration/test_paper_engine.py` (stale data trips and clears, queue overflow latches, pause refuses an entry and resume allows one) | M4 | tested |
| FR-14 | Alerts for fills, breakers, errors, login, end of day | alerts | Alert row commits with its cause (outbox) | `tests/integration/test_ops_db.py` (outbox retry with backoff; alert exists only after its cause commits; Telegram channel); breaker, kill, login, feed and end-of-day alerts in `tests/integration/test_paper_engine.py` | M4 | tested |
| FR-15 | Append-only audit trail | persistence | No UPDATE or DELETE on event tables (trigger and grants) | Append-only and role tests (schema, M1); `tests/integration/test_oms_db.py` (an order event per transition, M4a); `tests/integration/test_paper_engine.py` `test_scheduled_day_on_the_live_feed` (each order's state equals the last state its events recorded, M4c) | M4 | tested |
| FR-16 | Same code in backtest, paper and live | engine, strategy, backtest | Clock and broker injected | Golden backtests (M3, `tests/unit/backtest/test_golden.py`); replay of consumed bars (M6) | M3, M6 | planned |
| FR-17 | Daily ledger and venture ledger; Rs 25,000 stop latches | risk, persistence | Latch row; code ceiling Rs 25,000 | `tests/unit/oms/test_pretrade.py` (losses plus running costs); `tests/integration/test_oms_db.py` (latch event survives a new transaction, M4a); daily ledger in `tests/integration/test_oms_db.py` | M4 | tested |
| FR-18 | Reproducible research runs | backtest | Holdout spent once per strategy family; config versions immutable | Holdout uniqueness (schema, M1); `tests/integration/test_backtest_db.py` (second holdout refused, run records); research pipeline in `test_golden.py` | M3 | tested |

## Non-functional requirements

| Id | Requirement | Module | Constraint or invariant | Automated test | Gate | Status |
|---|---|---|---|---|---|---|
| NFR-01 | No order without a persisted intent | oms, persistence | Order row committed before the broker call | `tests/integration/test_oms_db.py` `test_intent_is_committed_before_the_broker_call` (lock lost between intent and call: PENDING_SUBMIT row, no broker call) | M4 | tested |
| NFR-02 | Unknown state blocks entries | risk, oms | UNKNOWN, mismatch or stale data blocks entries | `tests/unit/oms/test_pretrade.py` and `tests/integration/test_oms_db.py` (UNKNOWN order blocks entries; stale data flag, M4a); `tests/integration/test_ops_db.py` (intent unresolved after a restart becomes UNKNOWN; mismatches); `tests/integration/test_paper_engine.py` (stale data breaker, M4c) | M4 | tested |
| NFR-03 | Bar close to order under 500 ms p99 | engine | Latency budget | Full-day replay at 50x | M4 | planned |
| NFR-04 | Restart and recover in under 60 s | engine, deploy | Start-up reconciliation before trading | `tests/integration/test_paper_engine.py` `test_restart_mid_session_resumes_the_run` (same run, paper exchange rebuilt, start-up reconciliation CLEAN, entry not redone); `tests/integration/test_ops_db.py` (paper exchange rebuilt from the database). Timing on the VPS in M6 | M4, M6 | tested |
| NFR-05 | Engine needs only PostgreSQL and the broker | engine | API, alerts can be down | `tests/integration/test_ops_db.py` `test_broken_channel_fails_the_alert_not_the_engine`, `test_outbox_retries_with_backoff_then_sends`; the engine has no dependency on the API process | M4 | tested |
| NFR-06 | Under Kite rate limits | broker.ratelimit | Client-side limiter on every broker call | `tests/unit/oms/test_ratelimit_breakers.py` `test_order_burst_stays_under_kite_limits` (burst of 400 order calls: at most 8 in any second and 180 in any minute, none dropped) | M4 | tested |
| NFR-07 | Secrets never in code, git or logs | settings, observability | Redaction filter on all log output; YAML refuses secret keys | `tests/unit/test_logging.py`, `tests/unit/test_settings.py`; gitleaks CI job | M1 | tested |
| NFR-08 | Point-in-time recovery, lose at most 5 minutes | deploy | WAL archiving, nightly base backup | Weekly restore test | M5 | planned |
| NFR-09 | One correlation id from bar to fill | observability, engine | Every log line and event carries it | Trace one trade end to end | M4 | planned |
| NFR-10 | Determinism: pure strategy and risk, injected clock | clock, strategy, risk | No wall clock outside `algot.clock` | Golden backtests (`tests/unit/backtest/test_golden.py`: identical trade-list hashes) | M3 | tested |
| NFR-11 | Compliance: under 10 orders/s, static IP, no market orders | broker, persistence, (process) | MARKET and SL-M not representable (schema check); order rate ceiling 9/s in code | Market-order rejection (schema, M1); `tests/unit/oms/test_ratelimit_breakers.py` (rate limiter, ceiling); `tests/unit/test_no_real_orders.py` (no Kite order endpoint); signed checklist (A-COMPLIANCE, M5) | M4, M5 | tested |
| NFR-12 | Typed Python, 90% coverage on core, ADRs | (repo) | mypy strict, ruff, import-linter, coverage gate | CI job `checks` and `tests` | M1 | ci |
| NFR-13 | Running costs under about Rs 3,000 a month | persistence, (process) | Running costs count toward the venture stop | Monthly review | M5 | planned |

## Addendum rows

| Id | Requirement | Module | Constraint or invariant | Automated test | Gate | Status |
|---|---|---|---|---|---|---|
| A-SINGLE-ENGINE | Only one engine trades | engine | Advisory lock held for the process lifetime; orders stop when it is lost | `tests/integration/test_engine_lock.py`: second engine; lock connection killed idle and mid-order; SIGKILL releases | M1, M4 | tested |
| A-HARD-CEILINGS | Limits above code ceilings are refused | settings, risk | Venture stop, positions, notional, leverage, order window, MIS only | `tests/unit/test_settings.py` (config, M1); `tests/unit/oms/test_pretrade.py` `test_hard_ceilings_hold_at_runtime` (M4a) | M1, M4 | tested |
| A-UNKNOWN-LIVE | UNKNOWN treated as live | oms, risk | Exposure query includes UNKNOWN orders | `tests/unit/oms/test_ids_state_positions.py` (UNKNOWN is live); `tests/integration/test_oms_db.py` `test_unknown_entry_stays_live_and_blocks_entries` (counted in exposure, blocks the next entry) | M4 | tested |
| A-ONE-EXIT-ORDER | One exit-side order per position | oms | At most one working exit-side order per position | `tests/integration/test_oms_db.py` (partial unique index `uq_orders_one_live_exit_per_position`; stop replaced at the soft cap after the cancel; ADR-0022, M4a); stop fills during a target modify (M4c) | M4 | planned |
| A-EXIT-PRICING | Exit price policy | oms | Exits bypass the entry collar, never the circuit band; side-aware ladder | `tests/unit/oms/test_exit_pricing.py` (ladder steps, side-aware, band clamp, gap exit, stale depth and LTP, band escalation); `tests/integration/test_oms_exit_safety_db.py` `test_rejected_modify_is_replaced_by_a_fresh_exit_order` | M4 | tested |
| A-POSITION-FROM-EXECUTIONS | Position from signed executions | domain, oms, persistence | Net quantity equals the sum of signed_qty; sign matches order side | Execution sign trigger (schema, M1); `tests/unit/oms/test_ids_state_positions.py` (average cost, partial exits, crossing zero); `tests/integration/test_oms_db.py` (net quantity equals the sum of executions) | M4 | tested |
| A-DUAL-EXIT | Dual-exit handling | oms, reconcile | REVERSED detected within 5 s, flatten within 1 s (targets) | Four dual-exit scenarios | M4 | planned |
| A-INCIDENT | Incident sizing from broker net quantity | oms, reconcile | Closure needs two clean reconciliations 5 s apart | Remainder fill after STOP_UNKNOWN; restart mid-incident | M4 | planned |
| A-IDENTITY | Retry identity | oms, persistence | A lost place response never allocates a new sequence | `tests/unit/oms/test_ids_state_positions.py` (tags); `tests/integration/test_oms_db.py` `test_lost_place_response_keeps_identity_and_never_resubmits` | M4 | tested |
| A-ACCOUNT | Non-AlgoT positions block entries | oms.reconcile | Account is AlgoT-only in market hours | `tests/integration/test_ops_db.py` `test_foreign_position_is_a_mismatch_and_flags_the_account` (foreign position: MISMATCH, CRITICAL alert, `foreign_positions` flag blocks entries) | M4 | tested |
| A-DAY-END | Day-end escalation | calendar, oms | Position open at 15:15 alerts and blocks next session | `tests/integration/test_paper_session.py` `test_unfillable_position_escalates_and_blocks_the_next_session` | M4 | tested |
| A-DATA-PROVENANCE | Data provenance | marketdata, backtest | Live bars never overwritten; corrections logged before update; every bar points to its ingestion event; data hash on every run | M2: live insert-only, correction log, `candle_data_hash` (`tests/integration/test_marketdata_db.py`); M3: golden backtest includes data hash | M2, M3 | planned |
| A-COMPLETENESS | Data completeness categories | marketdata.completeness | Unresolved minutes stay in the denominator; no-trade only with live evidence | `tests/unit/marketdata/test_classification.py`; report in `tests/integration/test_marketdata_db.py` | M2 | tested |
| A-FILTER-EVIDENCE | Historical filter evidence | backtest, universe | Instrument-day without F&O evidence excluded; instrument-day without F&O ban, ASM/GSM or price-band evidence excluded (fail closed, ADR-0019); gate counts verified-label trades only | `tests/unit/backtest/test_universe.py` (incl. fail-closed cases), `test_acceptance.py` (A0) | M3 | tested |
| A-COMPLIANCE-EVIDENCE | Compliance data loaders with provenance | marketdata.compliance, backtest.db, backtest.acceptance | Every ingested file recorded with source, fetch time, SHA-256 (immutable); absence from a list counts only on covered dates; unknown layouts rejected; gate A0 PENDING and holdout refused while any session lacks a list | `tests/unit/marketdata/test_compliance.py`, `tests/integration/test_compliance_db.py` | M3 | tested |
| A-STATISTICS | Statistical method | backtest | Pigeonhole bootstrap lower bound; holdout once per family | Hand-computed bootstrap case (`tests/unit/backtest/test_stats.py`); second holdout refused (`tests/integration/test_backtest_db.py`) | M3 | tested |
| A-BROKER-TEST-ISOLATION | Broker test orders isolated | cli, oms, persistence | Tag prefix S or T matches run mode (trigger) | Tag-mode trigger (schema, M1); window refuses non-flat account | M6 | planned |
| A-COMPLIANCE | Compliance evidence | (process) | Signed checklist from primary sources, incl. NSE Circular 58/2026 | Not automated | M5 | manual |
