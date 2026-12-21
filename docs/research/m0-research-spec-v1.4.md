# AlgoT M0 Research Specification v1.4 (FROZEN 21 Dec 2026)

Status: **FROZEN. The owner froze revision 2 on 21 Dec 2026 (14:26 IST, decision card "Freeze rev 2, run the count").** Revision 2 followed two external reviews the owner shared the same day. No research run, the F0-T count included, uses this spec until the owner freezes it. Freezing fixes every rule, value, grid and decision rule below, including the F0-T rule; any later change creates v1.5. v1.2 and v1.3 stay frozen and unchanged. Date: 21 Dec 2026 · Milestone: M0 (research extension).

v1.4 adds one family, **ORB-T** (`orb_t`): the v1.2 ORB family with a daily-trend filter, a relative-strength filter, a cost-floor universe pre-filter and a choice of exit. It is a revised ORB, so it spends **ORB's one holdout run** (section 5). Every v1.2 rule, frozen value, gate and method applies unless a section below says "new". "v1.2 s4" points into `m0-research-spec-v1.2.md`.

## 0. Summary

- Source of the ideas: the owner's review of six trading podcasts (21 Dec 2026, learnings doc in the project). The common lessons: profits come from a few trend days, so let winners run and cut losers fast; trade with the higher-timeframe trend; prefer stocks stronger than the market; costs eat small edges.
- Base: ORB, because its walk-forward came closest (16 Dec run 2bbde754: long PF 0.93, short 0.91 after costs; gross positive, costs about twice the gross edge).
- New rules (sections 3.2 to 3.5): daily trend, relative strength against NIFTY 50, a pre-filter that drops stocks that cannot pass the cost rule, and an exit tunable (hold to the time exit, quick-failure exit, trailing exit). The 2R target is not part of ORB-T.
- Gates: v1.2 s10 A1 to A9 unchanged. A10 removed as in v1.3 s10, reported for information only.
- Expectation, stated before any run: **low.** The filters must roughly triple ORB's gross edge per trade to clear costs.

## 1. What does not change

Universe (v1.2 s3.1, point-in-time F&O cash, compliance fail-closed), session and bars (s2), ORB opening range, RVOL_OR, top-20 ranking, OR-direction rule, gap limit 8%, first breakout only, latest signal 11:00, index-direction filter on, band distance, short eligibility, order construction (0.10% chase, 2-bar TTL), stop types (or_opposite, or_mid, atr at 0.25 x ATR14d), cost model v1 with base and stress scenarios, **cost floor R ≥ 3 x round trip and width cap R ≤ 0.6 x ATR14d (unchanged, never loosened)**, sizing (Rs 500 risk, Rs 33,000 notional cap, 3 positions, Rs 1,500 daily loss cap, 3-loss breaker), time exits long 15:00 and short 14:50, flatten 15:10, simulation (s8.2), walk-forward layout and selection (s8.3, as v1.3 s7: 12-month train, 2-month test, 8 windows, neighbourhood-smoothed expectancy, at least 60 training trades, ties to the default), side decision (s8.4).

## 2. Data

All rules use data already in the database: 1-minute candles, daily bars built from them, the NIFTY 50 index bars and the compliance tables. No new data source. The trend rule needs 60 prior sessions; instrument-days with less history fail closed (no trade) and are counted.

## 3. Family ORB-T (new)

### 3.1 Base

v1.2 s4 ORB, every rule as written, with the additions below. Signals are on closed 1-minute bars with next-bar execution, as v1.2.

### 3.2 Daily trend (new, frozen)

SMA50(D) = mean of the 50 daily closes before session D (adjusted). SMA50_lag = the same mean ending 10 sessions earlier.

| Side | Rule |
|---|---|
| Long | previous close > SMA50(D) and SMA50(D) > SMA50_lag |
| Short | previous close < SMA50(D) and SMA50(D) < SMA50_lag |

Fewer than 60 prior daily bars: no trade (`trend_missing`). Uses previous sessions only, so it is known before 09:15.

### 3.3 Relative strength (new, frozen)

At the signal bar: stock move = signal close ÷ stock's 09:15 open − 1; index move = NIFTY 50 close of the same minute ÷ NIFTY 50 09:15 open − 1. Long needs stock move > index move; short needs stock move < index move. Index bar missing: no trade (as the index filter).

### 3.4 Cost-floor universe pre-filter (new, frozen)

Before the top-20 RVOL ranking, an instrument-day is dropped (`atr_below_cost_floor`) if 0.6 x ATR14d% < 3 x round-trip estimate%, with the round trip from `risk/costs.round_trip_estimate_pct` at the previous close, the instrument's bucket and the Rs 33,000 notional cap. Such a stock cannot pass the cost floor and the width cap with any stop, so v1.2 would skip it at the signal; dropping it first lets tradable stocks take its top-20 place. The sizing check at the signal (with the signal price) is unchanged and still applies.

### 3.4A Order of the filters (new, frozen)

Per instrument-day and side, in this order; the first failure ends the instrument-day:

1. Universe and compliance (v1.2 s3.1), before 09:15.
2. Opening range complete (all n bars usable), then the cost-floor pre-filter (3.4), then RVOL baseline, OR-not-flat, gap limit, RVOL_OR ≥ k.
3. Top-20 by RVOL_OR among the instruments still in (this is the only step where a dropped stock is replaced by the next one).
4. OR-direction rule, then the first close beyond the range (first breakout only, by 11:00).
5. At that breakout bar: daily trend (3.2), then relative strength (3.3), then v1.2's index-direction filter, band distance, short eligibility, then sizing with the cost floor and width cap.

A top-20 stock that fails step 5 is **not** replaced, and a stock that fails at its first breakout gets no second chance that day. Ranking is computed per parameter combination (it depends on n and k). Every skip is counted by reason in the report (`atr_below_cost_floor`, `trend_missing`, `trend`, `relative_strength`, `index_missing`, ...).

### 3.5 Exits (new)

No profit target. Every trade keeps its protective stop (v1.2 s4.5) and the time exits. The `exit` tunable adds one of:

| Value | Rule (frozen values) |
|---|---|
| `time` | Nothing more: stop or time exit (v1.2 ORB with target "none") |
| `fail` | Quick-failure exit: if no bar close within 30 bars of the entry fill has reached entry reference + 0.5R in the trade's favour, exit on the next bar |
| `trail` | Trailing exit on closes: once a bar close has reached reference + 1.0R, exit on the next bar when a close is 1.0R or more behind the best close since entry |

R = |entry reference − initial stop| (v1.2 s2). The fill price never redefines R: the +0.5R and +1R levels and the 1R trail distance are all measured from the entry reference with that R. Exits on closes are marketable on the next bar and costed like time and target exits (half-spread plus marketable slippage, charges). The values 30 bars, 0.5R, 1.0R and 1.0R are frozen, not tuned, and are not moved in A6.

Counting and order of events (frozen; matches `backtest/runner.py`):

- Bars are counted from the bar of the first entry fill (bar 0). The quick-failure check runs on the close of bar 30 and later. That bar's own close counts toward +0.5R: reaching it on bar 30 means no quick-failure.
- Within a bar: the resting protective stop is checked intrabar first. A stop that fills ends the trade, and no close-based rule runs for it.
- At the bar close, at most one exit reason is taken, in this order: flatten (15:10), time exit, quick-failure, trail. The best close is updated with the current close before the fail and trail tests.
- A close-based exit is filled from the next bar as a marketable exit, exactly like v1.2's time and target exits (`marketable_exit_fill`). From that bar the protective stop is no longer simulated separately; an exit not filled (volume cap, locked band) stays pending to the next bar.

### 3.5A Data integrity (new, frozen)

- Daily bars for the trend are built from the same Kite 1-minute history as the intraday bars (adjusted as of download, ADR-0016), so the trend and the 09:15 open use one adjustment basis.
- Relative strength uses the NIFTY 50 bar of the same minute and session as the signal bar. A missing or flagged (incomplete, excluded) index bar means no trade (`index_missing`), as v1.2's index filter.
- Instrument-days with fewer than 60 prior daily bars fail closed (`trend_missing`) and are counted.

### 3.6 Tunable grid (per side)

| Tunable | Values | Default |
|---|---|---|
| n (opening range, minutes) | 5, 15, 30 | 15 |
| k (RVOL_OR threshold) | 2.0 (fixed) | 2.0 |
| stop | or_opposite, or_mid, atr | or_mid |
| exit | time, fail, trail | time |

27 combinations per side, 54 in all. **k is fixed at 2.0, v1.2's own default, decided before any ORB-T count or result** (revision 2): the new hypothesis is the filters and the exit, so the exit keeps its three values; n and stop keep v1.2's values. The reason is sample size (an expected 100 to 200 trades cannot support 81 combinations a side), not any earlier result. Numeric tunables for robustness (A6): n and k (section 6).

## 4. Bias controls (new)

1. **Pre-registration.** This whole text, including the F0-T method and its decision rule (4A) and the grid (3.6), is frozen before ORB-T code touches real data, the F0-T count included. F0-T's result is then applied mechanically: drop, or run the walk-forward on the frozen grid. Nothing is chosen after seeing the counts.
2. **Walk-forward only.** Parameters are chosen on each 12-month training window and judged on the next 2 months, which they never saw.
3. **The pre-holdout period is not clean.** ORB's v1.2 walk-forward and the 18 Dec forensics (time-of-day, stop-width and market-trend splits) already looked at these months. v1.4 deliberately does **not** use any of the forensic leads (no entry-time cut, no stop-width cap), but the period is still familiar. So a walk-forward pass is necessary, not sufficient: **the holdout decides.**
4. **Search count reported, and what it is not.** The report states, separately: combinations evaluated (54 ORB-T; ORB's earlier 108; the Gate 1 single run; every rerun of ORB-T), combinations selected (one per side per window), and what was validated on unseen data (the walk-forward test windows, then the holdout once). A search count is a disclosure, not a multiple-testing correction; the holdout is the only clean test.
7. **Diagnostics, not gates.** After the run, from the OOS trades file and the candles: exit-reason mix, bars held, maximum favourable and adverse excursion (MFE, MAE) by exit type, profit given back by the trail, and how often a quick-failure exit was followed by +1R or +2R before the original stop or time exit. These explain the result; they do not change rules or the selection.
5. **Costs and gates unchanged.** Same cost model, stress scenario, cost floor, bootstrap and thresholds as v1.2 and v1.3. No family-specific relaxation.
6. **One family, both sides judged separately**; keeping the better of several families is not allowed (v1.3 s7).

## 4A. F0-T counts-only pre-check (new, frozen with the spec, runs before any P&L)

Our evidence says trade count is the first risk: plain ORB made 236 walk-forward OOS trades, and each ORB-T filter removes trades. So, as v1.3 s6 did for G1 and G2, a counts-only check runs first. It simulates no fill and computes no P&L, so it spends no test and reads no holdout session.

- Command: `algot backtest precheck --env backtest --families orb_t`.
- Counting: every instrument-day where ORB-T (all its filters on) proposes an entry that passes the cost floor and width cap, in the walk-forward test windows, at the frozen k = 2.0, each n (5, 15, 30) and each stop type as its own row; each side's best row counts. Slot limits, daily caps, the breaker and unfilled entries are ignored, so the raw figure is an upper bound.
- Holdout allowance: A1 counts holdout trades, so counts are multiplied by (test-window days + holdout days) / test-window days, from calendar dates (about 1.37). Holdout data is not read.
- Calibration: plain ORB is counted the same way. Realisation ratio = 236 (ORB's real completed walk-forward trades, run 2bbde754) ÷ plain ORB's count, capped at 1. ORB-T's calibrated projection = its count × that ratio × the holdout allowance. ORB-T's filters may convert signals to trades at a different rate, so this is an estimate, not a prediction.
- The report gives three numbers: raw projection, ORB-calibrated projection, and the 300 real completed trades A1 needs; plus the skip counts by reason.
- **Rule written before the count:** an ORB-calibrated projection below **300** drops ORB-T; the walk-forward is not run and ORB's holdout stays unspent. At or above 300, the walk-forward runs on the frozen grid with no change.

## 5. Holdout (new)

ORB-T spends **ORB's single holdout run** (12 Jun to 11 Dec 2026). The holdout record is written under family `orb`, so neither ORB nor ORB-T can run it again; its notes name `orb_t` as the family that spent it.

What has touched these months so far (checked 21 Dec 2026): no backtest P&L for any family. The movers review of 7 to 11 Dec computed filter verdicts only, no P&L. The F0 count for G1 and G2 and the Gate 1 runs stopped at 11 Jun 2026. Paper trading started 14 Dec, after the holdout. The owner and Claude did see the market live in these months, which no rule can undo. It runs only if ORB-T passes A1 to A4 and A6 to A9 on walk-forward data first. The report states how many families have now used these holdout months (G1 and G2 may also use them).

## 6. Pass gates

v1.2 s10 A1 to A9, unchanged: A1 at least 300 OOS trades (walk-forward plus holdout, enabled sides),

- **A1 counting contract (as coded):** a trade is a completed round trip: entry filled (a partial fill counts once), position closed. Signals that are refused by sizing or limits, or whose entry order never fills, are not trades. Walk-forward trades are those of the one combination selected per side per window, stitched across the 8 test windows; holdout trades use the same definition and the holdout parameters.
- **A6 (v1.2 s9.1, inherited):** each numeric tunable moved 20% either way from the selected value, one at a time, off-grid values allowed, profit factor > 1.0 on the pre-holdout period. For ORB-T: k is still moved (1.6 and 2.4) although the grid fixes it; n rounds to whole minutes (5 to 4 and 6, 15 to 12 and 18, 30 to 24 and 36). Stop and exit types are reported for every alternative, not gated. The frozen exit numbers (30 bars, 0.5R, 1R) are not tunables and are not moved.

Remaining gates: A2 profit factor ≥ 1.2 base and > 1.0 stress, A3 two-way bootstrap lower bound > 0, A4 at least 8 windows with two thirds positive, A5 holdout net expectancy > 0, A6 ±20% robustness on n and k, A7 no instrument above 15% of profit, A8 drawdown below Rs 10,000, A9 verified labels. A10 is removed (v1.3 s10, owner decision 18 Dec 2026); the report still shows mean monthly net P&L against Kite plus the VPS estimate, as information.

## 7. Out of scope

- VWAP pullback, G1 and G2 are not changed. The sector-index filter, results-day stocks, skip-day rules, retest and reversal entries and the swing track are not in v1.4.
- Paper and live: the engine and OMS do not yet carry exit plans (section 3.5). If ORB-T passes the gate, adding them to the runtime with tests comes before any paper use (hard rule 11, paper equals live).

## 8. Points for the owner to confirm before freezing

1. ORB-T as described, applied to ORB only (not VWAP, G1 or G2).
2. ORB-T spends ORB's one holdout.
3. Frozen exit values: quick-failure at 30 bars and +0.5R; trailing start +1R, distance 1R.
4. A10 reported but not a gate, as v1.3 s10.
5. Grid: k fixed at 2.0, 27 combinations a side (revision 2), decided now, before any count.
6. F0-T rule: ORB-calibrated projection below 300 drops ORB-T without a P&L run.
