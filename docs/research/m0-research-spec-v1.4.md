# AlgoT M0 Research Specification v1.4 (DRAFT, not frozen)

Status: **draft for the owner's sign-off, 21 Dec 2026.** No research run uses this spec until the owner freezes it. Freezing fixes every rule, value and grid below; any later change creates v1.5. v1.2 and v1.3 stay frozen and unchanged. Date: 21 Dec 2026 · Milestone: M0 (research extension).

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

### 3.5 Exits (new)

No profit target. Every trade keeps its protective stop (v1.2 s4.5) and the time exits. The `exit` tunable adds one of:

| Value | Rule (frozen values) |
|---|---|
| `time` | Nothing more: stop or time exit (v1.2 ORB with target "none") |
| `fail` | Quick-failure exit: if no bar close within 30 bars of the entry fill has reached entry reference + 0.5R in the trade's favour, exit on the next bar |
| `trail` | Trailing exit on closes: once a bar close has reached reference + 1.0R, exit on the next bar when a close is 1.0R or more behind the best close since entry |

R = |entry reference − initial stop| (v1.2 s2). Exits on closes are marketable on the next bar and costed like time and target exits (half-spread plus marketable slippage, charges). The values 30 bars, 0.5R, 1.0R and 1.0R are frozen, not tuned.

### 3.6 Tunable grid (per side)

| Tunable | Values | Default |
|---|---|---|
| n (opening range, minutes) | 5, 15, 30 | 15 |
| k (RVOL_OR threshold) | 1.5, 2.0, 3.0 | 2.0 |
| stop | or_opposite, or_mid, atr | or_mid |
| exit | time, fail, trail | time |

81 combinations per side, 162 in all. Numeric tunables for robustness (A6): n and k. The n and k values and stop types are v1.2's, kept as they were; none were narrowed using earlier results.

## 4. Bias controls (new)

1. **Pre-registration.** This text is frozen before ORB-T code touches real data. Rules, values and grid are not changed after any result is seen.
2. **Walk-forward only.** Parameters are chosen on each 12-month training window and judged on the next 2 months, which they never saw.
3. **The pre-holdout period is not clean.** ORB's v1.2 walk-forward and the 18 Dec forensics (time-of-day, stop-width and market-trend splits) already looked at these months. v1.4 deliberately does **not** use any of the forensic leads (no entry-time cut, no stop-width cap), but the period is still familiar. So a walk-forward pass is necessary, not sufficient: **the holdout decides.**
4. **Search count reported.** The report states the combinations run (162), plus ORB's earlier 108, the Gate 1 single run and every rerun of ORB-T.
5. **Costs and gates unchanged.** Same cost model, stress scenario, cost floor, bootstrap and thresholds as v1.2 and v1.3. No family-specific relaxation.
6. **One family, both sides judged separately**; keeping the better of several families is not allowed (v1.3 s7).

## 4A. F0-T counts-only pre-check (new, runs before the freeze)

Our evidence says trade count is the first risk: plain ORB made 236 walk-forward OOS trades, and each ORB-T filter removes trades. So, as v1.3 s6 did for G1 and G2, a counts-only check runs first. It simulates no fill and computes no P&L, so it spends no test and reads no holdout session.

- Command: `algot backtest precheck --env backtest --families orb_t`.
- Counting: every instrument-day where ORB-T (all its filters on) proposes an entry that passes the cost floor and width cap, in the walk-forward test windows. Permissive values: k = 1.5, each n (5, 15, 30) and each stop type as its own row; each side's best row counts. Slot limits, daily caps and unfilled entries are ignored, so the figure is an upper bound.
- Holdout allowance: A1 counts holdout trades, so the walk-forward count is multiplied by (test-window days + holdout days) / test-window days, from calendar dates (about 1.37). Holdout data is not read.
- Reference: plain ORB is counted the same way and reported, never judged, to show how far the upper bound sits above ORB's real 236 trades.
- **Rule written before the count:** scaled projection below **300** means ORB-T is dropped, the spec is not frozen and ORB's holdout stays unspent. At or above 300, the owner decides on the freeze with the counts in hand.

## 5. Holdout (new)

ORB-T spends **ORB's single holdout run** (12 Jun to 11 Dec 2026). The holdout record is written under family `orb`, so neither ORB nor ORB-T can run it again. It runs only if ORB-T passes A1 to A4 and A6 to A9 on walk-forward data first. The report states how many families have now used these holdout months (G1 and G2 may also use them).

## 6. Pass gates

v1.2 s10 A1 to A9, unchanged: A1 at least 300 OOS trades (walk-forward plus holdout, enabled sides), A2 profit factor ≥ 1.2 base and > 1.0 stress, A3 two-way bootstrap lower bound > 0, A4 at least 8 windows with two thirds positive, A5 holdout net expectancy > 0, A6 ±20% robustness on n and k, A7 no instrument above 15% of profit, A8 drawdown below Rs 10,000, A9 verified labels. A10 is removed (v1.3 s10, owner decision 18 Dec 2026); the report still shows mean monthly net P&L against Kite plus the VPS estimate, as information.

## 7. Out of scope

- VWAP pullback, G1 and G2 are not changed. The sector-index filter, results-day stocks, skip-day rules, retest and reversal entries and the swing track are not in v1.4.
- Paper and live: the engine and OMS do not yet carry exit plans (section 3.5). If ORB-T passes the gate, adding them to the runtime with tests comes before any paper use (hard rule 11, paper equals live).

## 8. Points for the owner to confirm before freezing

1. ORB-T as described, applied to ORB only (not VWAP, G1 or G2).
2. ORB-T spends ORB's one holdout.
3. Frozen exit values: quick-failure at 30 bars and +0.5R; trailing start +1R, distance 1R.
4. A10 reported but not a gate, as v1.3 s10.
5. Grid size (added 21 Dec after review): 162 combinations on an expected 100 to 200 trades invites overfitting. If F0-T passes, the proposal is to cut to about 27 a side (for example fix k = 2.0 and choose n, stop and exit), decided before the freeze and before any P&L.
