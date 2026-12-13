# AlgoT M0 Research Specification v1.2

Status: **frozen, approved by Raj on 13 Dec 2026** ("approve v1.2"; section 14). Supersedes v1.1 (approved 13 Dec 2026, kept unchanged in `m0-research-spec-v1.1.md`) and v1.0 (signed off 7 Dec 2026, kept unchanged in `m0-research-spec.md`) · Date: 13 Dec 2026 · Milestone: M0 · Readable copy: https://claude.ai/artifact/8QnspG39vSNyeKcSW6jGcJ

This document freezes what M3 will test and how a strategy passes. It implements the M0 row of the architecture roadmap (v2.1, section 10) as amended by the v2.1.1 Approval Addendum. Where this spec and those documents differ, the addendum wins, then v2.1, then this spec; any conflict found later is fixed here by a new spec version.

Raj signed off v1.0 on 7 Dec 2026 (section 12), so backtest work may start. v1.1 (section 13) changes only the session definition for the NSE closing auction; v1.2 (section 14) only the date of the F&O list a session uses. From now on, any change to a rule or a frozen value creates spec v1.1 (or later) and re-runs every affected backtest. A family whose holdout has been spent cannot be re-tested on that period under any version.

## 0. Summary

- Two strategy families, each judged on its own: **ORB** (opening-range breakout on stocks in play) and **VWAP pullback** (continuation after a pullback to session VWAP in a trending stock). Long and short rules are written separately; every place they differ is justified, and so is every place they stay the same.
- One trade per instrument per day per family. Signals on closed 1-minute bars only. Entries and exits are limit orders, executed from the next bar.
- Risk per trade ₹500 (0.5% of ₹1 lakh), at most ₹33,000 notional per position, at most 3 positions, daily loss cap ₹1,500. Capital is fixed at ₹1 lakh for research (no compounding).
- Costs: Zerodha's published intraday charges (about 0.106% of notional per round trip at ₹33,000) plus a spread and slippage model in three liquidity buckets. Stress: spread ×2, slippage ×1.5.
- Acceptance per family, as approved: ≥ 300 out-of-sample trades, profit factor ≥ 1.2 at base costs and > 1.0 under stress, two-way (day × instrument) bootstrap lower bound on expectancy > 0, ≥ 8 walk-forward windows with ≥ 2/3 positive, one holdout run per family, ±20% parameter robustness, ≤ 15% of profit from any one instrument, max drawdown < ₹10,000, and (decided at sign-off) monthly net profit above running costs.
- Each family has a small, counted search grid (54 combinations per side). Everything else is frozen.
- Section 12 records Raj's sign-off decisions, including the running-cost gate A10.

## 1. Scope and sources

In scope: rules for ORB and VWAP pullback (long and short), the universes, sizing and risk assumptions in the backtest, the cost model, the backtest and walk-forward method, the acceptance criteria and the paper-gate criteria.

Out of scope: engine, OMS and broker behaviour (architecture v2.1 and addendum), data acquisition (M2), and live scaling (M7).

Source documents:

| Document | Used for |
|---|---|
| AlgoT System Architecture Proposal v2.1 | SimBroker fill model, trading-day phases, pre-trade risk checks, roadmap gates, section 10 acceptance table |
| AlgoT v2.1.1 Approval Addendum | Approved decisions (section 1), universes (P0-04, P0-08), statistics (P0-06, P0-09), exit pricing (P0-01, P0-10), paper gate (P0-05, section 5) |
| Intraday Trading Knowledge Base (5 Dec 2026) | Strategy evidence: ORB on stocks in play (Zarattini, Barbon and Aziz), VWAP continuation, Indian practitioner rules |
| zerodha.com/charges, checked 6 to 7 Dec 2026 | Charge schedule (section 6.1) |
| Zerodha support: intraday auto square-off timings | MIS auto square-off at 15:25, ₹50 + GST per order |

## 2. Common definitions

All times are IST. A session is a normal NSE equity session, 09:15 to the stock's continuous-trading close on that date, as recorded in the reviewed NSE calendar (`nse_calendar.yaml`, `close_rules`). The close is 15:30, except for F&O stocks (NSE's closing-auction group) from 3 Aug to 4 Dec 2026, when continuous trading closed at 15:15. Sessions with other hours (Muhurat, special Saturday sessions) are excluded from research. *(v1.1; v1.0 said "09:15 to 15:30" for every stock and day.)*

Closing auction (v1.1): NSE's closing auction session (CAS) follows continuous trading for F&O stocks: 15:15 to 15:35 from 3 Aug to 4 Dec 2026, and 15:30 to 15:40 from 7 Dec 2026. Auction minutes are not trading minutes for research. They produce no bars, nothing signals or fills in them, and the completeness report does not expect them. The auction sets the official closing price. That price is the daily candle's close, so it is the "previous session close" in gap, ATR and price-band calculations; it is never treated as a 1-minute bar.

| Term | Definition |
|---|---|
| Bar | 1-minute candle labelled by its start time; bar `09:15` covers [09:15:00, 09:16:00). A bar is "closed" 2 s after its end (architecture v2.1, bar building). |
| Signal bar | The closed bar whose close satisfies an entry or exit rule. |
| Execution bar | The bar after the signal bar. Orders are sent at signal-bar close + 2 s + latency (default 1 s), so they act on the execution bar. |
| Tick | Price increment for the instrument on that date. Point-in-time tick size from NSE files where available; otherwise the current Kite instrument master value, labelled estimated. |
| ATR14d | Wilder's 14-day Average True Range from daily candles up to the previous session, on split- and bonus-adjusted prices. In ₹, and as ATR% = ATR14d / previous close. |
| VWAP | Session VWAP from 09:15: Σ(TP × V) / ΣV over bars so far, TP = (H + L + C) / 3. Computed by AlgoT from its own bars in both research and live, never taken from Kite's `average_price`, so research and live agree. |
| RVOL | Today's volume over a window divided by the mean volume over the same clock window in the previous 14 sessions. Needs at least 12 of those 14 sessions with complete data, otherwise the instrument-day has no RVOL and cannot signal. |
| R | Initial risk per share = \|entry reference price − initial stop\|. Results are reported in ₹ and in R. |
| Gap | Today's 09:15 open / previous session close − 1, on adjusted prices. |
| Index direction | Nifty 50 index close on the signal bar compared with the Nifty 50 09:15 open. Up if above, down if below. (Index candles carry no volume, so index VWAP is not used.) |
| Round-trip cost estimate | Charges (section 6.1) + entry and exit spread and slippage (section 6.2) for the instrument's bucket at the planned quantity, as a % of notional. |

Data hygiene rules for every strategy:

- Bars flagged incomplete or excluded (architecture bar rules; addendum P1-02, P1-07) are never used as signal bars. An ORB instrument-day with any incomplete opening-range bar is skipped. A VWAP instrument-day is skipped from the first point where fewer than 95% of bars since 09:15 are complete.
- Lookbacks (ATR14d, RVOL averages, liquidity) use adjusted prices and volumes. Same-day prices are raw. Executions are always raw.
- The 09:15 bar may include pre-open matched volume (addendum P1-02). RVOL compares like with like across days, so the convention mostly cancels; M2's broker-candle comparison settles it and the research report states which convention the data uses.

## 3. Universes

As approved (addendum section 1 and P0-04, P0-08).

### 3.1 Acceptance and execution universe

Point-in-time F&O-eligible NSE cash equities (series EQ), rebuilt for each session from data available before 09:15 that day. An instrument-day is in the universe only if every filter passes:

| Filter | Rule (frozen) | Historical evidence | Label |
|---|---|---|---|
| F&O eligibility | In NSE's stock-derivatives list of the previous trading session (the newest list known before 09:15; v1.2) | NSE contract and bhavcopy archives | Verified, else instrument-day excluded (also when no previous session's list is loaded) |
| F&O ban | Not in the NSE F&O ban list (market-wide position limit) that day | NSE daily ban-list archive | Verified, else estimated |
| Price | Previous close between ₹100 and ₹6,000 | Candles | Verified |
| Liquidity | 20-session median daily traded value ≥ ₹25 crore | Daily candles | Verified |
| Circuit | Not locked at a price band on the previous close; entry rules below keep 2% away from any band | NSE price-band files where archived, else band-implied proxy | Verified or estimated |
| Surveillance | Not under ASM or GSM framework | NSE archives where available | Verified or estimated |
| MIS and short eligibility | Assumed eligible because F&O-eligible | No Zerodha history | Estimated, always |
| Spread | From liquidity bucket (section 6.2) | No historical quotes | Estimated, always |

Why these values: the price floor keeps the tick small against the stop and keeps out low-priced names prone to erratic prints; the ceiling keeps at least 5 shares inside the ₹33,000 cap so rounding changes risk by at most about 20%; ₹25 crore median traded value is the floor of the least liquid cost bucket. F&O-ban days are excluded for both sides because ban-period flows (forced unwinds, no fresh derivatives positions) are abnormal and Zerodha may restrict MIS on them; this is checked in the M5 compliance list.

Each trade stores which filters were verified and which estimated. Acceptance metrics use only trades whose filters are all verified except the two always-estimated ones (spread, MIS), and the report says that those two rest on proxies.

### 3.2 Research benchmark universe

Point-in-time Nifty 500 (index_membership) with the same daily filters except F&O eligibility and ban. Results are reported separately as a robustness benchmark and are never cited as achievable performance (P0-04). Zerodha's historical MIS short eligibility for non-F&O names is unknown, so benchmark short results carry an extra caveat.

### 3.3 Survivorship

Kite history lacks most delisted or removed stocks. The M2 completeness report states, for the acceptance universe, how many point-in-time members have full, partial and no history, and the research report shows results for the full and partial cohorts. Cost stress does not correct this gap. Raj decides after M2 whether to buy vendor data.

## 4. ORB: opening-range breakout on stocks in play

### 4.1 Idea and evidence

On days when a stock trades far more volume than usual in its first minutes ("in play"), a break of the opening range in the direction of the opening move tends to continue. The only cost-inclusive published test (Zarattini, Barbon and Aziz, US stocks 2016 to 2023) found the edge concentrated in the top 20 stocks by opening relative volume, with a 5-minute range and an exit at the close. Independent replications are mixed, and NSE has fewer news-driven stocks in play, higher costs and different microstructure. This spec tests the idea on NSE; it does not assume the US result.

### 4.2 Opening range length and earliest signal time

The opening range (OR) is the first N minutes: bars 09:15 to 09:15 + N − 1.

- **Default N = 15.** Reasons: NSE opens from a call auction (09:00 to 09:08), and the first few 1-minute bars carry the widest spreads, erratic prints and possibly pre-open volume, so a 5-minute range on NSE is mostly noise from the auction; 15 minutes is the most common Indian practitioner range (Knowledge Base, Flattrade); and it still leaves most of the active first hour (09:15 to 10:15) for the breakout.
- **Research grid N ∈ {5, 15, 30}.** 5 matches the published study; 30 tests whether a wider, more settled range works better given NSE's opening noise.
- **Earliest signal time is derived, not set:** the first bar that can signal is the bar starting at 09:15 + N, which closes at 09:15 + N + 1. With the 2 s close delay and 1 s latency, the earliest order goes out at about 09:31:03 for N = 15, 09:21:03 for N = 5 and 09:46:03 for N = 30. All are inside the engine's entry window (09:20 to 14:45).
- **Latest signal bar close: 11:00 (frozen).** ORB is a morning-momentum setup; after the active first hour a break of the 09:15 range reflects other forces, and a later cut-off would make the strategy a generic breakout.

### 4.3 Stocks-in-play selection (at OR end)

| Step | Long | Short | Why the same or different |
|---|---|---|---|
| RVOL over the OR window | RVOL_OR ≥ k | RVOL_OR ≥ k | Same: abnormal participation is the core of the idea regardless of direction. k is tuned separately per side. |
| OR direction | OR close > OR open | OR close < OR open | Mirror: the study only traded in the direction of the opening move. Flat OR (close = open): no trade either side. |
| Gap sanity | Absolute gap ≤ 8% | Absolute gap ≤ 8% | Same: beyond 8% the stock is near or at dynamic price bands and fills are unreliable in both directions. Not tuned. |
| Ranking | Top 20 by RVOL_OR across both sides | same list | One list: the study's top-20 cut. The same stock cannot be both, because OR direction picks one side. |

Only instruments on that day's candidate list can signal.

### 4.4 Entry

| Rule | Long | Short | Why |
|---|---|---|---|
| Trigger | First closed bar from 09:15 + N to 11:00 with close > OR high | First such bar with close < OR low | Closed-bar confirmation, not a touch: the engine acts only on closed bars, and a touch cannot be timed inside a 1-minute candle without assumptions. Mirror logic; no reason found for a different trigger. |
| Index direction | Index up | Index down | Same principle (trade with the market, Gujral). Frozen to keep the search small; the report also shows results without this filter as a diagnostic, never used for selection. |
| Band distance | Signal close at least 2% from both price bands | same | Same: near a band a long cannot exit into a lower lock and a short cannot cover into an upper lock. For F&O stocks without fixed bands, the dynamic band (±10% of base price) is used and labelled estimated. |
| Short eligibility | Not needed | MIS short-eligible (proxy, section 3.1) | Shorts only: a retail short exists only as an intraday MIS position. |
| Order | Buy limit at signal close × (1 + 0.10%), rounded up to tick | Sell limit at signal close × (1 − 0.10%), rounded down to tick | Mirror. 0.10% chase lets a marketable limit fill on the next bar without paying for a runaway bar; it is inside the 0.5% entry collar. |
| Unfilled | Cancel after 2 bars; keep any partial fill | same | Same. |
| Priority | When several signals close on the same bar, higher RVOL_OR first, then instrument token | same | Deterministic and reproducible. |

### 4.5 Stop

Initial stop, one research parameter with three values (per side):

| Stop type | Long | Short |
|---|---|---|
| `or_opposite` | OR low − 1 tick | OR high + 1 tick |
| `or_mid` (default) | (OR high + OR low) / 2 − 1 tick | midpoint + 1 tick |
| `atr` | entry reference − 0.25 × ATR14d | entry reference + 0.25 × ATR14d |

Default `or_mid`: the full opposite side of a 15-minute range is often more than half a day's ATR, which forces a tiny position and makes the trade a bet on the whole day; the midpoint still sits behind the range's own structure. `atr` is the published study's approach (it used 10% of ATR, which NSE costs cannot support; 25% is the tightest that clears the cost floor for most liquid names).

Stop filters (frozen), applied after computing R from the entry reference (signal close):

- **Cost floor:** R ≥ 3 × round-trip cost estimate. Otherwise skip. Costs then take at most a third of a losing trade's R. Without this rule tight stops turn the costs (about 0.2% to 0.5% a round trip) into most of the risk.
- **Width cap:** R ≤ 0.6 × ATR14d. Otherwise skip. Wider stops make the trade a full-day directional bet with a position too small to matter.

The protective stop is a stop-limit order. Limit offset beyond the trigger: max(0.5%, 0.1 × ATR%) (frozen), so it fills in a normal fast move; a gap through the limit is handled by the SimBroker and the exit ladder (section 8.2).

Why stops are symmetric: downside moves in equities are faster than upside ones, so long stops slip more in sell-offs, while short stops slip more in squeezes. There is no NSE data in hand to set different stop rules, so the rule is the same and the cost model and report treat each side's stop slippage separately (section 6.3 short-squeeze stress).

### 4.6 Targets and exits

| Exit | Long | Short | Why |
|---|---|---|---|
| Target | Research: `none` (default) or 2R. When set, exit when a bar closes ≥ entry + 2R | Close ≤ entry − 2R | Default `none` follows the study: its edge came from a fat right tail that fixed targets cut off. 2R tests whether NSE moves are shorter. |
| Time exit | Bar closing at 15:00 | Bar closing at 14:50 | **Different.** An MIS short not covered by the broker's auto square-off is delivered short and goes to the exchange auction, with penalties that can far exceed one trade's risk. A long that misses has no such penalty. Shorts get 20 minutes before the engine's 15:10 flatten instead of 10, so the exit ladder (which reaches the band and pages Raj within 30 s) has ample time. |
| Engine flatten | 15:10 (architecture) | 15:10, shorts first | Engine rule; listed for completeness. |
| Re-entry | None that day | None that day | One trade per instrument per day per family, both sides. A stopped breakout that re-breaks is a different, untested setup. |

Exit by target or time is executed by modifying the protective stop into a marketable limit (one exit-side order, architecture v2.1), priced side-aware (addendum P0-10).

## 5. VWAP pullback continuation

### 5.1 Idea and evidence

In a stock that has trended on one side of its session VWAP with above-normal volume, the first pullback that holds at VWAP and then resumes tends to continue the trend. Evidence is weak: widely used by practitioners (Aziz; Flattrade's "pull back to VWAP and bounce"), with no rigorous published test. That makes this family the second candidate (v2.1 roadmap: ORB first) and is why its rules are kept close to the practitioner description, with few tunables.

### 5.2 Definitions

- b = β × ATR14d, the VWAP tolerance band, in ₹. β is a research parameter (per side).
- In play: RVOL_cum(t) = cumulative volume from 09:15 to t, divided by the 14-session mean of cumulative volume to the same clock time. Required ≥ k_v.
- Earliest signal bar close: 10:00 (frozen). Needs 45 bars so VWAP is stable and the trend test has 30 bars after the opening noise.
- Latest signal bar close: 14:00 (frozen). After that a 2R move has too little time before the 15:00 / 14:50 time exits.

### 5.3 Rules

Each instrument-day runs a small state machine per side: IDLE → ARMED → TOUCHED → (signal) or back to IDLE. Once a trade is taken, or the day's limits stop entries, the instrument is done for the day.

| Step | Long | Short | Why the same or different |
|---|---|---|---|
| Trend (ARMED) | At bar t: at least m of the last 30 closes above VWAP; VWAP(t) > VWAP(t − 30); highest high of the last 30 bars ≥ VWAP(t) + 3b | At least m of the last 30 closes below VWAP; VWAP(t) < VWAP(t − 30); lowest low of the last 30 bars ≤ VWAP(t) − 3b | Mirror structure. A trend on either side of VWAP is defined the same way; the extension clause (3b, frozen) ensures there was a move to pull back from. |
| In play | RVOL_cum(t) ≥ k_v | same | Same reason as ORB; k_v tuned per side. |
| Touch (TOUCHED) | Armed, and a bar with low ≤ VWAP + b and close ≥ VWAP − b | Armed, and a bar with high ≥ VWAP − b and close ≤ VWAP + b | Mirror. Rallies inside downtrends are often sharper (short covering) than dips inside uptrends, so a short's touch may overshoot VWAP more; this is handled by tuning β separately per side rather than guessing an asymmetric default without NSE evidence. |
| Invalidation | Any close < VWAP − b before the trigger: back to IDLE (must re-arm) | Any close > VWAP + b | Mirror. A close through the band means the trend failed. |
| Trigger | Within 5 bars after the touch bar (frozen): first bar with close > previous bar's high and close > VWAP | Close < previous bar's low and close < VWAP | Mirror "resumption" definition; 5 bars keeps the trigger tied to this pullback. |
| Index direction | Index up | Index down | Same as ORB, frozen, reported with and without. |
| Band distance, short eligibility, F&O ban | As ORB | As ORB | Same reasons as ORB. |
| Order, TTL, priority | As ORB (0.10% chase, 2 bars), priority by RVOL_cum | same | Same. |

### 5.4 Stop, target, exits

| Rule | Long | Short | Why |
|---|---|---|---|
| Stop | min(lowest low since touch, VWAP(signal) − b) − 1 tick | max(highest high since touch, VWAP + b) + 1 tick | Mirror. The stop sits beyond both the pullback extreme and the VWAP band, where the continuation idea is proven wrong. |
| Stop filters | Cost floor 3× and width cap 0.6 × ATR14d, as ORB | same | Same reasons. VWAP stops are tighter than ORB's, so more VWAP signals will fail the cost floor; the report counts them. |
| Target | Research: 1.5R, 2R (default) or `extreme` (session high at signal time) | 1.5R, 2R or session low | A continuation trade expects a retest of the trend's extreme; 2R is the default because Indian practitioner guidance targets 1.5 to 2× risk and a pullback trade has a natural limit. `extreme` is skipped (no trade) if it is less than 1R away. |
| Time exit | 15:00 | 14:50 | Same asymmetry as ORB (short-delivery auction risk). |
| Re-entry | None that day | None that day | As ORB. |

## 6. Cost model (charge model v1)

### 6.1 Zerodha charges, equity intraday (NSE)

From zerodha.com/charges, checked 6 to 7 Dec 2026. Stored as charge model version `zerodha-eq-intraday-2026-12`. Applied per executed order, per side.

| Charge | Rate | Side |
|---|---|---|
| Brokerage | 0.03% or ₹20 per executed order, whichever is lower | Both |
| STT | 0.025% | Sell |
| NSE transaction charge | 0.00307% | Both |
| SEBI turnover fee | ₹10 per crore (0.0001%) | Both |
| Stamp duty | 0.003% | Buy |
| IPFT (NSE) | ₹0.01 per crore | Both (negligible, included) |
| GST | 18% of (brokerage + transaction charge + SEBI fee) | Both |
| Auto square-off by Zerodha | ₹50 + GST per order | Only if a position reaches 15:25; the backtest charges it to any position its 15:10 flatten fails to close by 15:25 |

Worked example, ₹33,000 bought and sold at the same price: brokerage 2 × ₹9.90 = ₹19.80; STT ₹8.25; transaction ₹2.03; SEBI ₹0.07; stamp ₹0.99; GST ₹3.94. **Total ₹35.07, 0.106% of notional.** Brokerage reaches the ₹20 cap only above ₹66,667 per order, which our ₹33,000 cap never does, so costs scale almost linearly with size.

Charges are estimated per execution and stored with the model version (addendum P0-02, P1-12). The monthly check against Zerodha statements updates the model as a new version; past estimates are never rewritten.

### 6.2 Spread and slippage buckets

Kite's 1-minute candles carry no quotes, so these are starting values, estimated not measured, and calibrated in paper trading. Bucket by 20-session median daily traded value (MDTV), reassessed each session:

| Bucket | MDTV | Half-spread | Marketable slippage | Stop slippage |
|---|---|---|---|---|
| A | ≥ ₹500 crore | 0.02% | 0.02% | 0.05% |
| B | ₹100 to 500 crore | 0.04% | 0.04% | 0.10% |
| C | ₹25 to 100 crore | 0.07% | 0.07% | 0.20% |

- Half-spread is the cost from mid to the touch. It is never less than half a tick / price.
- Slippage is the cost from the touch to the fill, applied to marketable orders and, larger, to triggered stops. The two never overlap (architecture v2.1).
- The reference price for a fill is the execution bar's open, treated as the mid. (Trade prints alternate between bid and ask; this assumption is stated in every report.)
- A marketable entry or exit pays half-spread + marketable slippage; a triggered stop pays half-spread + stop slippage, in the adverse direction.

Typical round trips (charges + spread + slippage), as % of notional: bucket A 0.19% with a marketable exit, 0.22% with a stop exit; bucket B 0.27% / 0.33%; bucket C 0.39% / 0.52%.

### 6.3 Stress scenarios

| Scenario | Change | Use |
|---|---|---|
| Base | As above | Gate: PF ≥ 1.2, bootstrap, walk-forward |
| Stress (gate) | Half-spread × 2, both slippages × 1.5 | Gate: PF > 1.0. The ×2 spread stands in for the 90th-percentile spread until paper data measures it (architecture v2.1); after paper calibration the measured 90th percentile replaces it. |
| Short squeeze (reported) | Short-side stop slippage × 2 | Shows how much the short side depends on stop fills in up-moves |
| Double costs (reported) | Everything × 2 | Shows the margin of safety |

## 7. Position sizing and risk assumptions in the backtest

Backtests simulate the risk engine's limits so results reflect what the engine would have allowed (architecture v2.1 pre-trade checks; values below frozen for research).

| Item | Value | Note |
|---|---|---|
| Capital | ₹1,00,000, fixed | No compounding: every trade is sized off ₹1 lakh so results across time are comparable |
| Leverage | 1x | Approved |
| Risk per trade | ₹500 (0.5%) | Includes estimated round-trip costs |
| Quantity | floor(min(500 / (R + cost per share), 33,000 / entry reference)) | Skip if 0 |
| Notional cap per position | ₹33,000 | Capital / max positions, so a third position is never blocked by the first two at 1x. With stops under about 1.5% this cap binds and actual risk is below ₹500; reports show ₹ and R. |
| Max open positions | 3 per family run | Working and unfilled entry orders count (architecture: the order row is the reservation) |
| Gross exposure | ≤ ₹1,00,000 | Follows from the two rows above |
| Daily loss cap | ₹1,500: realised + open mark-to-market + charges paid + estimated exit costs | Hit: no new entries that day; open positions keep their stops and exits |
| Consecutive-loss breaker | 3 losing trades in a day | No new entries that day |
| Orders per day | 40 | Signals beyond are skipped and counted |
| Venture stop | ₹25,000 | Not simulated inside a single run (it is a venture-level latch), but every report shows the worst cumulative loss from any start date against it |

Each family's acceptance run uses all three position slots on its own. A combined ORB + VWAP run, sharing slots and loss limits, is reported before paper trading but does not gate either family.

## 8. Backtest method

### 8.1 Data

- Canonical research data: `kite_hist` 1-minute candles (architecture data-source contract), all reliable history, at least 2 years before the holdout. Index candles for Nifty 50. Daily candles for ATR and liquidity.
- Data cutoff date D_end is fixed and recorded when M3 starts. Every run stores the data hash, spec version, config version and charge-model version.
- The M2 completeness report (five categories, addendum P1-07) is attached to every research report. Its expected minutes follow each stock's session (section 2): for F&O stocks from 3 Aug to 4 Dec 2026, 09:15 to 15:14 (360 bars), not 375. Instrument-days below the completeness rules in section 2 are skipped and counted.

### 8.2 Simulation

The same Strategy code runs in research, paper and live (architecture: strategies see closed bars only, return proposals, and never see money or the broker). The backtester replays bars through the risk checks in section 7 and the SimBroker:

- Orders act no earlier than the execution bar, after the 2 s close delay and 1 s latency, never at a price inside the signal bar.
- Entry limit: fills at execution-bar open plus half-spread and marketable slippage if that is inside the limit; otherwise fills at the limit only if a later bar trades through it by at least one tick; otherwise cancelled after its TTL.
- Fill size per bar capped at 10% of that bar's volume; the rest keeps working (partial fills).
- Stop-first when a bar touches both stop and target. Targets and time exits act on closed bars, so a target exit is always one bar after the bar that closed beyond it.
- Stop-limit: triggered when a bar trades at or through the trigger; fills at the worse of the trigger and the bar's open, less half-spread and stop slippage. If the bar gaps beyond the stop's limit and never returns, the stop is unfilled and is converted on the next bar to a marketable exit on the addendum's ladder, priced from that bar's open.
- No fills on a bar locked at a price band. A position that cannot exit stays open and marked to market.
- Session end (v1.1): the last bar of a session is the bar before the stock's continuous-trading close (section 2). A position still open after that bar is auto-squared off by the broker. Where Zerodha's square-off time (15:25) falls after that close, as the spec assumed for F&O stocks from 3 Aug to 4 Dec 2026 (Zerodha's actual times in that window were earlier: 15:10 or 15:12, see section 13 point 2; the modelling is unchanged), the square-off charge applies at the last bar, and the exit is filled at that bar's close less half-spread and stop slippage. The 15:10 engine flatten and the time exits come before 15:15, so this only applies when the flatten fails.
- Charges per execution from the charge model.
- Deterministic: same data, spec, config and seed give byte-identical trade lists (golden tests, architecture v2.1).

### 8.3 Walk-forward

- Pre-holdout period: from the first reliable date to D_end − 6 months.
- Rolling training window 12 months; test window 3 months; step 3 months; test windows never overlap.
- At least 8 test windows. If the pre-holdout period is too short for 8 three-month windows after a 12-month training window, the test window shrinks to fit, down to 2 months. If even that does not give 8 windows (less than 28 months of pre-holdout data), M3 cannot gate and the report says so.
- In each training window, every combination of the family's research grid (section 9) is run per side. Selection rule: the combination with the highest **neighbourhood-smoothed** net expectancy per trade, i.e. the mean of its own expectancy and that of its immediate grid neighbours, among combinations with at least 60 training trades. Ties go to the default value. This favours plateaus over isolated peaks.
- The selected combination is then run untouched on the following test window. Stitching the test windows gives the out-of-sample (OOS) record used by the gate.

### 8.4 Side decision

A family is tested long and short. Before the holdout, using walk-forward OOS trades only: a side whose OOS net expectancy is ≤ 0 at base costs is disabled for that family, and the family's gate is then computed on the remaining side alone. This decision is recorded, counted as a search, and never revisited after the holdout run.

### 8.5 Holdout

- The final 6 months before D_end. Excluded from every run by default (addendum P0-06, P0-09).
- Final frozen parameters: the selection rule applied to the last 12 months before the holdout, per enabled side.
- One holdout run per family, ever, recorded in the database. After it, no version of that family may run on that period; further evidence must come from paper trading or later, unused data.

## 9. Research-tunable versus frozen parameters

Everything not listed as tunable is frozen (v1.0, unchanged in v1.1). Tunables are tuned per side, inside walk-forward training windows only.

### 9.1 Tunable (search grid)

| Family | Parameter | Values | Default |
|---|---|---|---|
| ORB | Opening-range length N (min) | 5, 15, 30 | 15 |
| ORB | RVOL_OR threshold k | 1.5, 2.0, 3.0 | 2.0 |
| ORB | Stop type | or_opposite, or_mid, atr (0.25 × ATR14d) | or_mid |
| ORB | Target | none, 2R | none |
| VWAP | Band β (× ATR14d) | 0.05, 0.10, 0.15 | 0.10 |
| VWAP | RVOL_cum threshold k_v | 1.0, 1.5, 2.0 | 1.5 |
| VWAP | Trend closes on the trend side of VWAP, m of last 30 | 20, 25 | 25 |
| VWAP | Target | 1.5R, 2R, extreme | 2R |

Grid size: 54 combinations per side per family, 216 in all. The report states the number actually run, including any reruns.

Robustness (gate, section 10): each numeric tunable moved 20% either way from its frozen value (off-grid values are allowed for this test; N rounds to whole minutes, so 15 becomes 12 and 18), one at a time, keeps profit factor above 1.0 on the pre-holdout period. Categorical tunables (stop type, target) are reported for every alternative, not gated.

### 9.2 Frozen

| Area | Frozen values |
|---|---|
| Common | 1-minute bars; closed-bar signals; next-bar execution with 2 s close delay and 1 s latency; entry chase 0.10%; entry collar 0.5%; entry TTL 2 bars; one trade per instrument per day per family; index-direction filter on; 2% band distance; absolute gap ≤ 8% (ORB) |
| Universe | Section 3.1 filters and thresholds |
| Risk | Section 7 values |
| Stops | Cost floor 3 × round trip; width cap 0.6 × ATR14d; stop-limit offset max(0.5%, 0.1 × ATR%) |
| Timing | ORB latest signal 11:00; VWAP earliest 10:00, latest 14:00; time exit long 15:00, short 14:50 |
| ORB | Top-20 candidate list; OR-direction rule; RVOL lookback 14 sessions |
| VWAP | Extension 3b; trigger within 5 bars; 30-bar trend window |
| Costs | Section 6 (charge model v1, buckets, stress multipliers) |
| Method | Section 8 walk-forward, selection rule, side decision and holdout rules |

## 10. Acceptance criteria (per family)

Approved in v2.1 section 10 and addendum P0-09, stated here as the M3 gate. Metrics use acceptance-universe trades with verified labels (section 3.1). Expectancy is net ₹ per completed trade (a trade with partial fills counts once).

| # | Criterion | Rule |
|---|---|---|
| A1 | Sample | At least 300 completed OOS trades across walk-forward test windows and the holdout (enabled sides only) |
| A2 | Profit factor | ≥ 1.2 at base costs and > 1.0 under the gate stress scenario, on walk-forward OOS trades |
| A3 | Joint bootstrap | Two-way pigeonhole bootstrap (days and instruments drawn independently with replacement; a trade enters once for every time both its day and its instrument are drawn), 10,000 resamples, percentile interval, fixed and reported seed, on walk-forward OOS trades at base costs: 95% lower bound of expectancy per trade > 0 |
| A4 | Walk-forward | At least 8 test windows; net expectancy > 0 in at least two thirds of them |
| A5 | Holdout | One run per family; net expectancy > 0 at base costs. Reported separately, never pooled into A3. |
| A6 | Robustness | Section 9.1 rule: profit factor > 1.0 for every ±20% move of a numeric tunable |
| A7 | Concentration | No single instrument contributes more than 15% of net OOS profit |
| A8 | Drawdown | Maximum drawdown of the stitched OOS equity curve < ₹10,000 at planned size |
| A9 | Tradability | Results shown for verified-label trades; estimated filters named |
| A10 | Running costs | Mean net OOS P&L per calendar month at planned size, over the walk-forward test windows, exceeds monthly running costs: Kite Connect ₹500 plus the VPS's actual monthly bill, as recorded in the venture ledger. |

Reported with every result, not gated: trade, day and instrument counts per side; bootstrap method and seed; a 5-day moving-block bootstrap as a sensitivity; results by side, by month, by liquidity bucket, by time of entry, by exit reason, by gap size, by expiry day vs other days; Nifty 500 benchmark; with and without the index filter; longest losing streak; worst days; tail losses; skipped-signal counts by reason; survivorship cohorts; search count; stress and double-cost results; worst cumulative loss against the ₹25,000 venture stop.

Multiple testing: each family must pass on its own. Testing both and keeping the better is not allowed; if both pass, both may go forward. If ORB fails, VWAP pullback is next inside the 12-week research budget, or the venture stops (v2.1 roadmap).

## 11. Paper-gate criteria (M6)

As approved (addendum section 1, P0-05 and section 5), per family that passes M3:

- 8 calendar weeks and 60 completed trades per strategy, whichever is longer.
- Path coverage: at least 5 each of long and short entries (enabled sides only), stop exits, target exits, time or flatten exits and partial fills; fewer means a scenario drill on live data.
- Replaying the bars the engine consumed gives identical signals; every difference against broker candles categorised, none unexplained.
- Zero unresolved reconciliation mismatches or UNKNOWN orders; one mid-session restart recovered; every breaker exercised.
- Cost-model calibration (this spec): the engine logs best bid and ask at every order. At the end of the gate, if the median measured half-spread in any bucket exceeds the model, the bucket is updated (new charge-model version) and the M3 acceptance backtest is re-run with the new costs and the same frozen parameters. The family must still meet A2. This is a cost update, not re-tuning.

These prove operational readiness, not statistical significance.

## 12. Sign-off decisions

Raj signed off this spec on 7 Dec 2026 ("M0 signed off and all 3 yes") and decided the three open points:

1. **Running-cost gate: adopted as A10.** Kite Connect (₹500 a month) and the VPS count against the ₹25,000 venture stop but not inside a trade's P&L, so a family must also earn more than it costs to run (section 10, A10).
2. **Counting the 300 trades: kept as approved.** A1 counts walk-forward test and holdout trades together; the bootstrap (A3) uses walk-forward trades only.
3. **Short-side time exit at 14:50: confirmed.** Shorts exit 10 minutes before longs because an uncovered MIS short goes to the exchange auction.

Version 1.0 was frozen on 7 Dec 2026. Versions 1.1 and 1.2 record their changes in sections 13 and 14; any later change creates a new spec version (see the top of this document).

## 13. Changes in v1.1 (13 Dec 2026)

**Decision (Raj, 13 Dec 2026, option A):** keep 3 Aug to 4 Dec 2026 in research, walk-forward and the holdout, and use the real 15:15 continuous-trading close for F&O stocks on those days, rather than exclude the window.

Why: the first real Kite download showed F&O stocks' last 1-minute bar at 15:14 (360 bars) in that window, so v1.0's "09:15 to 15:30" session was wrong for the whole universe there. The window is likely to lie inside the six-month holdout before D_end, so dropping it would shrink the holdout to about two months. The frozen strategy times all fall before 15:15: the latest ORB signal (11:00), the latest VWAP signal (14:00), the time exits (15:00 long, 14:50 short) and the 15:10 flatten. Using the real close therefore changes no entry or exit rule. Sources: SEBI circulars of 16 Jan and 15 Oct 2026, NSE CAS circulars of 18 Mar and 3 Dec 2026 (see `docs/marketdata.md`).

| Section | v1.0 | v1.1 |
|---|---|---|
| 2 Session | 09:15 to 15:30 for every stock | 09:15 to the stock's dated continuous-trading close from the NSE calendar (15:15 for F&O stocks, 3 Aug to 4 Dec 2026) |
| 2 Closing auction | not mentioned | Auction minutes are non-trading: no bars, signals or fills. The auction price is the official daily close |
| 8.1 Completeness | 375 expected minutes a day | Expected minutes follow the stock's session (360 for F&O stocks in the window) |
| 8.2 Session end | auto square-off at 15:25 | At the last bar before the close when that is earlier than 15:25 |

Unchanged: every rule, tunable, frozen value, cost, acceptance criterion and paper-gate criterion.

**Approval (Raj, 13 Dec 2026):** "approve v1.1", as drafted. This covers the session-end rule in section 8.2: in the window, a position still open after the 15:14 bar is charged the auto square-off and exits at that bar's close, less half-spread and stop slippage, not at the auction price.

Runs: no strategy has yet been run on real data under v1.0, so no result has to be discarded. All real-data research, walk-forward and holdout runs are stamped v1.1 (`SPEC_VERSION`), and the code follows the calendar for session length, the prior-close lock time and the session-end square-off. No holdout has been spent.

v1.0 stays unchanged in `docs/research/m0-research-spec.md` as the signed-off record. This file is the full text of v1.1.

### Still open

1. **Session-end rule (section 8.2): decided** by the approval above.
2. **Zerodha MIS square-off times in the window (checked 13 Dec 2026):** `flatten_escalate` 15:15 and the hard order window end 15:20 fall at or after the 15:15 close, inside the auction transition, where continuous orders are not accepted. For equity MIS in closing-auction (F&O) stocks, Zerodha's times were 15:10 from 3 Aug 2026 (Zerodha post on X, seen only in search results), 15:12 per Zerodha's update dated 10 Aug 2026 (the start day is not stated; zerodha.com/z-connect/updates), and 15:25 for all equity from 7 Dec 2026 (zerodha.com/z-connect/general/changes-to-closing-auction-session-cas). Earlier text in this spec assumed 15:25 for the whole 3 Aug to 4 Dec window; that was wrong. No rule, frozen value, code or `SPEC_VERSION` changes: the modelled exit (last bar's close plus the charge) stays as is, about 2 to 5 minutes later than Zerodha's real square-off in that window, and the effect on backtests is negligible because the engine flattens everything from 15:10. For paper and live trading nothing changes from 7 Dec, while the 15:30 close holds.
3. **Backtest code: done.** Session length per instrument-day follows the calendar (`backtest/session.py`), the RVOL completeness rule uses that length, the prior-close lock check uses the session's last bar, and a session that closes before 15:25 is squared off at its last bar. `SPEC_VERSION` is "1.1" (now 1.2, see section 14).
4. **Re-runs:** none exist to discard (no real-data run yet). These runs on real data are all done under v1.1 (now v1.2, see section 14): the completeness report, the research (walk-forward) runs per family and side, the side decision, and the robustness and stress runs, then each family's single holdout. The synthetic golden tests use 2025 dates and 375-bar days, and they did not change.

## 14. Changes in v1.2 (13 Dec 2026)

**Decision and approval (Raj, 13 Dec 2026):** "approve v1.2". Research backtests use the previous trading session's NSE F&O list for day D, the same rule as the trading engine (paper and live; `docs/oms.md`, "Paper and live parity", approved "yes, previous day").

Why: section 3.1 builds each session's universe "from data available before 09:15 that day", but D's own F&O list comes from D's bhavcopy, published after D's close. Research on the database used D's list, which is one day of look-ahead for stocks entering or leaving F&O on D. The engine cannot know D's list in the morning, so research and live now use the same list.

| Section | v1.1 | v1.2 |
|---|---|---|
| 3.1 F&O eligibility | In NSE's stock-derivatives list on that date (code used D's list) | In the previous trading session's list. No previous session's list loaded means no evidence: the instrument-day is excluded (fail closed, ADR-0019) |

Unchanged: everything else, including the v1.1 session rules. The F&O ban, price-band and surveillance lists keep their own dating (`docs/compliance.md`). The session length (section 2) follows the same F&O evidence, so on the first day of a window a stock joining F&O that day keeps the normal 375-bar session; that edge only matters on 3 Aug 2026.

Code: `algot backtest` builds its dataset with `fo_membership_from_previous_session=True`, the flag the engine already uses, and `SPEC_VERSION` is "1.2".

Runs: still none on real data, so nothing is discarded. Every real-data research, walk-forward and holdout run is stamped v1.2. No holdout has been spent.

Not part of v1.2 and not approved: a morning cross-check of the F&O list against Kite's NFO instrument master (`docs/oms.md` P2).

## Notes on earlier documents

- The Knowledge Base's ORB starting point used a stop at a fraction of the 14-day ATR. This spec defaults to `or_mid` and keeps ATR as a tested alternative, because NSE costs do not support the study's 10%-of-ATR stop.
- Gap fades are not in scope for M0, although short selling is now allowed.
- Zerodha's current support page gives MIS auto square-off at 15:25. The engine flattens from 15:10 either way.
