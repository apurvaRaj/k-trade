# ADR-016: Store Kite history as delivered; adjust only for later corporate actions

- Status: Accepted for review (7 Dec 2026, M2). Refines addendum v2.1.1 "Prices: candles are stored raw".
- Source: M2 implementation; Kite Connect developer forum answers on historical data (Sep/Oct 2025)

## Context

The addendum says candles are stored raw and corporate-action adjustment is applied when
research reads them. Kite's historical API does not serve raw prices: its candles are
adjusted for splits and bonuses (prices and volumes) as of the day they are downloaded. A
bar downloaded before a split and the same bar downloaded after it differ. Applying our own
adjustment on top of Kite's would adjust twice.

## Decision

- `kite_hist` rows are stored exactly as Kite delivered them. `candles_1m.ingested_at` records
  when the row was last written, which is the date Kite had adjusted it to.
- On read, a bar is adjusted only for actions whose ex-date is after both its own date and the
  date it was last downloaded (`algot.marketdata.corporate_actions.adjustment_factor`). Live
  bars are raw, so every later action applies to them.
- A re-download after a split changes many rows. Each change is logged in a
  `candle_correction` event before the update (provenance rule), so the correction log shows
  the split. Runs hash the rows they read (`runs.data_hash`), so a re-download changes the hash.
- Executions and live decisions use raw live prices, as the addendum requires.

## Alternatives rejected

- Un-adjusting Kite data back to raw: needs a complete corporate-action history including
  actions Kite applied that we never recorded; any gap silently corrupts old prices.
- A second, vendor raw-price source: cost and a second reconciliation for no research gain.

## Consequences

Research reads consistent adjusted series whatever the download date. The correction log
grows when a split occurs on a stock whose history is re-downloaded; that is intended.
Kite's own factors are trusted for actions before the download date; a spot check against
NSE corporate-action records is part of the first real-data run (docs/marketdata.md).
