# ADR-016: Store Kite history as delivered; record download dates; re-pull after new actions

- Status: Accepted (Raj, 10 Dec 2026; amended the same day with his review answers). Refines
  addendum v2.1.1 "Prices: candles are stored raw".
- Source: M2 implementation; Kite Connect developer forum answers on historical data (Sep/Oct
  2025); Raj's answers on PR #4.

## Context

The addendum says candles are stored raw and corporate-action adjustment is applied when
research reads them. Kite's historical API does not serve raw prices: its candles are
adjusted for splits and bonuses (prices and volumes) as of the day they are downloaded. A
bar downloaded before a split and the same bar downloaded after it differ. Applying our own
adjustment on top of Kite's would adjust twice, and two chunks of one stock pulled on either
side of a split would not line up.

## Decision

- `kite_hist` rows are stored exactly as Kite delivered them. `candles_1m.ingested_at` records
  when each row was last written.
- **Download date per instrument.** `hist_downloads` keeps, per instrument, the covered date
  range, the oldest download day among its stored bars (`oldest_pull_on`) and the latest
  (`last_pull_on`). A backfill that covers the whole recorded range resets `oldest_pull_on`;
  a partial one does not, because the other bars keep their older basis. The row is written
  only after all of that instrument's requests succeeded.
- **Re-pull after a new split or bonus.** A history is stale when a recorded split or bonus
  has an ex-date on or after `oldest_pull_on`, before today, and after the start of the
  covered range. A pull on the ex-date itself is not trusted to include the action.
  `algot data corporate-actions` reports how many histories are stale, and
  `algot data repull-adjusted` re-downloads each stale instrument's whole range (one
  `hist_repull` event each), so the series shares one adjustment basis again.
- A re-download that changes rows logs each change in a `candle_correction` event before the
  update (provenance rule), so the correction log shows the split. Runs hash the rows they
  read (`runs.data_hash`), so a re-pull changes the hash.
- Read-time adjustment stays as a fallback for the window between an ex-date and the re-pull:
  a bar is adjusted only for actions whose ex-date is after both its own date and the date it
  was last written (`corporate_actions.adjustment_factor`). Live bars are raw, so every later
  action applies to them.
- Executions and live decisions use raw live prices, as the addendum requires.

## Alternatives rejected

- Un-adjusting Kite data back to raw: needs a complete corporate-action history including
  actions Kite applied that we never recorded; any gap silently corrupts old prices.
- A second, vendor raw-price source: cost and a second reconciliation for no research gain.
- Read-time adjustment alone, without re-pulls: it depends on our corporate-action list being
  complete for every chunk boundary; a re-pull makes Kite's own adjustment the single basis.

## Consequences

Research reads one consistent adjusted series per instrument. The correction log grows when
a split occurs on a stock whose history is re-pulled; that is intended. A re-pull costs about
one request per 55 days of history per stock (around 20 requests for 3 years). Kite's own
factors are trusted for actions before the download date; the spot check of one split and
one bonus against NSE records stays a step of the first real-data run (docs/marketdata.md).
