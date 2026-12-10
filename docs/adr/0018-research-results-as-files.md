# ADR-018: Research results as files referenced from `runs`; floats in the decision path

- Status: Accepted for review (10 Dec 2026, M3)
- Source: M3 implementation; architecture v2.1 (FR-18, data provenance), M0 spec section 8

## Context

A walk-forward run is 54 parameter sets per side over two or more years: tens of thousands
of simulated trades per family, plus scenario, benchmark and robustness reruns. The schema's
`signals`, `orders` and `executions` tables model live order flow with broker identities,
tag rules and append-only audit; backtest trades do not fit them and would bloat them.

The decision path also replays every bar of every universe member (VWAP pullback) through
Python, so per-bar arithmetic cost matters.

## Decision

- Every research command writes one `runs` row (`mode = backtest`, `config_version_id`,
  `data_hash`, `strategy_family`, `holdout_used`, `git_sha`) before it starts and completes it
  at the end. Spec version, charge-model version, parameters, output directory and the
  SHA-256 of the trade list go in `runs.notes`.
- Trade lists (CSV), reports (Markdown, JSON) are written under `research.output_dir/<run id>/`.
  The CSV is canonical (sorted, fixed formatting) so its hash is the golden-test fingerprint.
- The holdout run inserts its `runs` row with `holdout_used = true` before reading any
  holdout bar, so the partial unique index spends the holdout even if the run then fails.
- No new tables and no migration in M3.
- Strategy, risk and fill arithmetic use floats in rupees. Every price that becomes an order
  is rounded to the instrument tick in integer paise (`algot.domain.ticks`); persisted values
  stay NUMERIC. Reports round money to paise.

## Alternatives rejected

- Writing simulated orders and executions into the live tables: wrong identities, triggers
  and audit semantics for simulated flow, and millions of rows per research run.
- A `backtest_trades` table now: possible later if querying across runs is needed; a
  migration in M3 would also collide with the parallel M2 follow-up migration.
- Decimal throughout the decision path: roughly an order of magnitude slower per bar, for no
  gain once order prices are tick-exact.

## Consequences

Research artefacts live on disk next to the database; backups of `var/research` matter
(M5 backup scope). Cross-run queries read files, not SQL.
