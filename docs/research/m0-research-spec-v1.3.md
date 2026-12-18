# AlgoT M0 Research Specification v1.3

Status: **frozen, approved by the owner on 18 Dec 2026** ("freeze the draft", after deciding both open points the same day). Adds families G1 and G2 to v1.2, which stays frozen and unchanged. Date: 18 Dec 2026 · Milestone: M0 (research extension). Approval freezes the rules only. Strategy code, the `SPEC_VERSION` bump to "1.3", the pre-check and every research run each need their own PR or the owner's separate go-ahead. Any later change to a rule or frozen value creates spec v1.4.

**v1.2 stays frozen and is not edited.** Every v1.2 rule, frozen value, gate and method applies unchanged to the new families, unless a section below says "new". Section numbers like "v1.2 s6" point into `m0-research-spec-v1.2.md`. v1.3 only adds two strategy families  and one pre-check. It changes nothing for ORB or VWAP pullback.

## 0. Summary

- New family **G1, gap-and-go** (stocks in play): trade in the direction of a large opening gap that holds for the first 5 minutes, on a break of the first-5-minute range.
- New family **G2, previous-day range breakout**: trade a break of the previous session's high or low, on a day that opens inside that range.

- Each family is judged on its own against v1.2 s10 (A1 to A10), long and short written separately.
- **The main risk is the cost rule, not the signal.** v1.2 s4.5 requires R ≥ 3 × round-trip cost and R ≤ 0.6 × ATR14d. For the three liquidity buckets that means a stop at least 0.66%, 0.99% and 1.56% of price away, and an instrument ATR% of at least 1.1%, 1.65% and 2.6% (section 1). Several stop choices below can fail this for most instrument-days. They are flagged "COST RISK" and a counts-only feasibility pre-check (section 6) is proposed before any walk-forward run.
- Holdout: one run per new family, on the existing holdout period. The ORB holdout stays untouched and unspent.

## 1. Cost rule check (applies to every family below)

Rule (v1.2 s4.5, frozen, not changed here): R = |entry reference − initial stop| must satisfy 3 × round-trip cost estimate ≤ R ≤ 0.6 × ATR14d, otherwise the signal is skipped and counted.

Round-trip estimate with a stop exit (v1.2 s6.2, the figure `risk/costs.round_trip_estimate_pct` uses): bucket A 0.22%, B 0.33%, C 0.52% of notional.

| Bucket (20-session median traded value) | Min stop distance (3 × cost) | Min ATR% for any stop to pass (floor ÷ 0.6) | Min ATR% if stop is 0.25 × ATR14d |
|---|---|---|---|
| A, ≥ ₹500 crore | 0.66% | 1.10% | 2.64% |
| B, ₹100 to 500 crore | 0.99% | 1.65% | 3.96% |
| C, ₹25 to 100 crore | 1.56% | 2.60% | 6.24% |

Reading: a stop tighter than the "Min stop distance" is skipped, never widened (widening would change risk per trade and is a rule change). Stops that are a small fraction of ATR14d (such as the 0.25 × ATR style) mostly fail unless the stock is unusually volatile. Gap days are volatile days, which is why G1 is the better fit; G2 stops are the weaker fit (section 4.4).

For each family the draft states which stops may fail. Estimates are reasoning, not measurements; section 6 measures the pass rate without computing any P&L.

## 2. Common rules for the new families (new)

Unchanged from v1.2 and applying to all new families: universe (s3.1, benchmark s3.2), session and bar definitions (s2), signals on closed 1-minute bars with next-bar execution, order construction (0.10% chase limit, 2-bar TTL, 0.5% collar, priority rule), index-direction filter on, 2% band distance, short eligibility for shorts, stop-limit offset max(0.5%, 0.1 × ATR%), cost model (s6, charge model v1 and stress), sizing and risk (s7: ₹500 risk, ₹33,000 notional cap, 3 positions, ₹1,500 daily loss cap, 3-loss breaker, 40 orders), simulation (s8.2), one trade per instrument per day per family, no re-entry, time exits long 15:00 and short 14:50, engine flatten 15:10.

New common definitions:

| Term | Definition |
|---|---|
| First-5 range | High and low of bars 09:15 to 09:19 (5 bars). Fixed at 5 minutes, not tuned. |
| PDH, PDL | Previous session's high and low, from 1-minute bars of the previous continuous session (not the auction), on adjusted prices. |
| Gap | As v1.2 s2: today's 09:15 open ÷ previous session close − 1. |
| RVOL_5 | RVOL (v1.2 s2) over the first 5 bars. |

Two families on the same stock and day (G1 and G2): they never overlap by construction (G2 requires the open inside the previous range; G1 requires a gap of at least g). Each family runs separately with its own three slots, as in v1.2 s7.

## 3. G1: gap-and-go (stocks in play)

### 3.1 Idea and evidence

A large opening gap on high volume reflects news or an order-flow imbalance, and the move that holds through the first minutes tends to continue (Knowledge Base, "stocks in play"). This is the same "in play" idea as ORB, but selected by the gap instead of by the opening range. Evidence on NSE is not established here; the family is a hypothesis to test, not a result.

### 3.2 Universe

Acceptance and execution universe, v1.2 s3.1, unchanged. Benchmark reported separately as in s3.2.

### 3.3 Candidates (at 09:20, after the first-5 bars close)

| Step | Long | Short |
|---|---|---|
| Gap | gap ≥ +g | gap ≤ −g |
| Gap cap | gap ≤ 8% (frozen, as ORB) | |gap| ≤ 8% |
| In play | RVOL_5 ≥ k | RVOL_5 ≥ k |
| Gap holds | No first-5 bar closes below the previous close, and the 09:19 bar close is above the 09:15 open | No first-5 bar closes above the previous close, and the 09:19 close is below the 09:15 open |
| Ranking | Top 20 by RVOL_5 across both sides | same list |

### 3.4 Entry

First closed bar from the 09:20 bar to the 10:15 signal bar (latest signal bar close 10:15, frozen) with close > first-5 high (long) or close < first-5 low (short). Order, TTL, index filter, band distance and priority as in v1.2 s4.4. Long and short mirror each other; no reason to differ is known.

### 3.5 Stop (tunable, per side)

| Type | Long | Short |
|---|---|---|
| `range_opposite` | first-5 low − 1 tick | first-5 high + 1 tick |
| `range_mid` (default) | midpoint of first-5 range − 1 tick | midpoint + 1 tick |
| `atr` | entry reference − 0.25 × ATR14d | entry reference + 0.25 × ATR14d |

**COST RISK.** A 5-bar range is narrow. On a gap day it is usually wider than a quiet-day range, but `range_mid` is half of it and commonly falls below 0.66% to 1.56%, so many signals will be skipped by the cost floor. `atr` at 0.25 passes only for ATR% ≥ 2.6% to 6.2% (section 1) and is likely to fail for most stocks in buckets A and B. `range_opposite` is the most likely to pass. The pre-check (section 6) reports the pass rate per stop type and bucket before anything runs. The cost floor is not loosened.

Stop filters: v1.2 cost floor and width cap, unchanged.

### 3.6 Targets and exits

Target (tunable): `none` (default) or 2R. Time exit 15:00 long, 14:50 short; flatten 15:10. Exit mechanics as v1.2 s4.6.

### 3.7 Tunable grid (per side)

| Parameter | Values | Default |
|---|---|---|
| Gap threshold g | 1.0%, 2.0%, 3.0% | 2.0% |
| RVOL_5 threshold k | 2.0, 3.0 | 2.0 |
| Stop type | range_opposite, range_mid, atr | range_mid |
| Target | none, 2R | none |

36 combinations per side, 72 for the family. Frozen: first-5 range length, gap cap 8%, top-20 list, latest signal 10:15, RVOL lookback 14 sessions.

## 4. G2: previous-day range breakout

### 4.1 Idea and evidence

When a stock opens inside the previous session's range and then breaks the previous high or low on above-normal volume, the breakout can extend as stops and breakout orders clear (practitioner rule; Knowledge Base). Published tests on NSE are not known to the author of this draft; this is a hypothesis.

### 4.2 Universe

As G1.

### 4.3 Entry

| Step | Long | Short |
|---|---|---|
| Open inside range | PDL < 09:15 open < PDH | same |
| In play | RVOL_cum(t) ≥ k (v1.2 s5.2 definition) | same |
| Trigger | First closed bar from 09:30 to 11:30 with close > PDH | First closed bar with close < PDL |
| Earliest and latest signal | 09:30 and 11:30 (frozen). 09:30 keeps the first 15 minutes of auction noise out; 11:30 keeps the setup a morning one. | same |
| Index, band distance, order, TTL, priority | As v1.2 s4.4 | same |

Mirror long and short. A narrow-range previous day (NR) filter is not included in v1.3, to keep the search small.

### 4.4 Stop (tunable, per side)

Stop = level ∓ s × ATR14d, one tick beyond: long `PDH − s × ATR14d − 1 tick`, short `PDL + s × ATR14d + 1 tick`, with s one of the grid values below. The stop therefore sits behind the broken level, and R = (close − PDH) + s × ATR14d for a long, mirrored for a short.

**COST RISK, the strongest in this draft.** R is at least s × ATR14d plus the overshoot past the level. With s = 0.25 the stop is at least 0.25 × ATR; the section 1 table shows that passes only in volatile names (ATR% ≥ 2.6% in bucket A). s = 0.5 is the only grid value likely to clear the floor in bucket A and B for ATR% around 1.5% to 2.5%, and it is close to the width cap of 0.6 × ATR14d (R = 0.5 ATR plus overshoot can exceed 0.6 ATR and be skipped by the cap). Expect a thin pass window. The pre-check reports it. If it is empty for a side, that side is not worth a walk-forward run.

### 4.5 Targets and exits

Target (tunable): `none` (default) or 2R. Time exits and flatten as v1.2.

### 4.6 Tunable grid (per side)

| Parameter | Values | Default |
|---|---|---|
| RVOL_cum threshold k | 1.0, 1.5, 2.0 | 1.5 |
| Stop offset s (× ATR14d) | 0.25, 0.35, 0.5 | 0.35 |
| Target | none, 2R | none |

18 combinations per side, 36 for the family. Frozen: earliest and latest signal, open-inside-range rule, trigger on close.

## 5. G3: gap fade (NOT INCLUDED)

The owner decided on 18 Dec 2026 to leave gap fade out of v1.3. No rules, code or runs exist for it. It may be proposed in a later spec.

## 6. Pre-check before any walk-forward run (new)

Gate F0 (included by owner decision, 18 Dec 2026), run only after v1.3 is frozen, **counts only, no P&L**: for each new family, side, stop type and bucket, count the instrument-days where the entry trigger fires and R passes the cost floor and width cap, over the pre-holdout period (the holdout months are excluded from the pre-check as from every run). The report states the projected number of completed trades. If the projected number of trades falling inside the 8 OOS test windows is below 300 for a family (both enabled sides together, before the holdout adds its share), the family is dropped as unable to reach A1; the exact threshold is written in the report before the count is read. A side with no instrument-days passing the cost rule in any bucket is dropped. This count looks at signal geometry, never at returns, so it does not use up any test. It is a pre-registered feasibility screen, not a tuning step.

## 7. Walk-forward, holdout and pass gates (all new families)

**Walk-forward windows.** As v1.2 s8.3: pre-holdout period from the first reliable date to D_end − 6 months. With the research period set on 15 Dec 2026 (12 Feb 2024 to 11 Dec 2026, holdout 12 Jun to 11 Dec 2026) the pre-holdout period is 12 Feb 2024 to 11 Jun 2026, about 28 months. With a 12-month training window that fits fewer than 8 three-month windows, so the test window shrinks to 2 months and gives 8 windows, the same layout as the ORB run. Selection: neighbourhood-smoothed expectancy with at least 60 training trades, ties to the default. Under G2 or G1 with thin cost-floor pass rates, 60 training trades may not be reached in some training windows; such a window uses the default combination and the report counts it.

**Side decision.** As v1.2 s8.4, from walk-forward OOS trades only, before the holdout.

**Holdout.** As v1.2 s8.5: final 6 months, **one holdout run per family, ever, recorded in the database**. G1, G2 each get their own single run on 12 Jun to 11 Dec 2026, after their own walk-forward and robustness runs pass. **The ORB holdout stays untouched and unspent.** The holdout period is shared by several families; the report must say how many families have used it, because the more families that look at the same months, the weaker a positive result there becomes. No family is run on the holdout unless it has passed A1 to A4 and A6 to A10 on walk-forward data first.

**Pass gates.** Identical to v1.2 s10: A1 at least 300 OOS trades (walk-forward plus holdout, enabled sides), A2 profit factor ≥ 1.2 base and > 1.0 stress, A3 two-way bootstrap lower bound > 0, A4 at least 8 windows with at least two thirds positive, A5 holdout net expectancy > 0, A6 ±20% robustness on numeric tunables (G1: g, k; G2: k, s), A7 no instrument above 15% of profit, A8 drawdown below ₹10,000, A9 verified labels. **A10 (running-cost gate) is removed, see section 10.** Multiple testing: each family must pass on its own; testing several and keeping the best is not allowed.

**Search count.** G1 72, G2 36, G3 none. The report states the number actually run, including reruns.

## 8. Unchanged and out of scope

- v1.2 universe, session, cost model, risk, simulation and method: unchanged.
- ORB and VWAP pullback rules: unchanged. The ORB walk-forward failed in the 16 Dec run; v1.3 does not revise ORB. A revised ORB would be a separate, pre-registered spec.
- No code, config, server or backtest change is made by this draft. After approval, a separate PR adds the strategy code, bumps `SPEC_VERSION` to "1.3" and adds tests. Research runs need the owner's separate go-ahead and the server schedule decision (17:00 auto-stop).

## 9. Owner decisions (18 Dec 2026, decided before freezing)

1. Feasibility pre-check (section 6): **yes, included.**
2. Gap fade G3: **left out.**

Not a decision but flagged: G2's stop is the most exposed to the cost rule. If the pre-check shows no pass window for a side, that side is dropped rather than the rule loosened.

## 10. Pre-registered amendment: running costs leave the gates (owner decision, 18 Dec 2026)

Decided before any G1 or G2 code or run exists, so it is pre-registered and cannot be tuned to a result. The owner decided that the AWS and Kite monthly bills are tracked separately and are not part of the system's accounting. The system only judges actual trades and trade costs.

| Item | v1.2 | v1.3 (this amendment) |
|---|---|---|
| Gate A10 (monthly net P&L above Kite ₹500 plus the VPS bill) | Required | **Removed for every family.** A1 to A9 are unchanged. |
| ₹25,000 venture stop | Counts trading losses plus running costs | **Counts trading losses and trade costs only** (brokerage, statutory charges, spread and slippage). AWS and Kite bills are excluded. The ₹25,000 amount is unchanged. |
| Trade-level cost rule (v1.2 s4.5: R ≥ 3 × round-trip cost; s6 cost model and stress) | Required | **Unchanged and kept.** Section 1 of this spec still applies in full. |
| Reports | Worst cumulative loss against the ₹25,000 venture stop | Same, computed on trading losses and trade costs only. The report may show running costs as information, outside any gate or limit. |

Effects:

- The earlier ORB walk-forward (16 Dec) is not re-scored: it fails A2, A3, A4, A6 and A7 regardless of A10, and the ORB holdout stays unspent. VWAP pullback has not been run, so no result changes.
- Removing A10 makes a thin-edge family easier to pass on the monthly-profit test. It does not touch the cost rule, the bootstrap, profit factor, drawdown or any other gate, so the evidence bar for an edge is unchanged. The report states that A10 no longer applies.
- **Code is not changed by this amendment.** The venture stop (hard rule 4), the `running_costs` ledger and `research.vps_monthly_inr` still behave as before until a separate code PR (with an ADR for the ceiling) makes them match. Until then the code is stricter than the spec, which is the safe side.

