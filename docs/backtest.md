# Research backtests (M3)

What M3 built, how it maps to the frozen M0 research spec v1.0, the choices made where the
spec leaves room (for Raj to confirm), and what still needs real data. Sources:
[M0 spec](research/m0-research-spec.md) sections 2 to 10, architecture v2.1 (SimBroker,
pre-trade checks, FR-05, FR-16, FR-18), addendum v2.1.1 (P0-01, P0-06, P0-09, P0-10),
ADR-0008, ADR-0016, ADR-0018.

There is no order code here: the backtester simulates fills on bars and never imports the
broker.

## Components

| Module | Does | Spec |
|---|---|---|
| `domain/types.py`, `domain/ticks.py` | Bar, entry proposal, side, evidence label; tick rounding in integer paise | 2 |
| `strategy/base.py` | `Strategy` protocol, `InstrumentDay` context, frozen common values, session clock | 2, 9.2 |
| `strategy/orb.py` | ORB per side: opening range, stocks in play, top-20 list, first breakout, three stop types, targets | 4 |
| `strategy/vwap_pullback.py` | VWAP pullback per side: IDLE, ARMED, TOUCHED state machine, stop, three targets | 5 |
| `risk/costs.py` | Charge model `zerodha-eq-intraday-2026-12`, buckets A/B/C, scenarios base, stress, short squeeze, double | 6 |
| `risk/sizing.py` | Quantity formula, cost floor (R >= 3 x round trip), width cap (R <= 0.6 ATR) | 4.5, 7 |
| `risk/limits.py` | Positions incl. working entries, daily loss cap incl. open MTM and exit costs, 3-loss breaker, 40 orders | 7 |
| `backtest/universe.py` | Point-in-time daily universe with evidence labels; ATR14d (Wilder); RVOL baselines | 2, 3 |
| `backtest/simbroker.py` | Pessimistic fills: next bar, open as mid, 10% volume cap, stop-limit gaps, band locks | 8.2 |
| `backtest/runner.py` | One session at a time: fills, marks, exits, then signals and risk; many parameter sets share one pass over the data | 7, 8.2 |
| `backtest/walkforward.py` | Window plan, grid runs, neighbourhood-smoothed selection, side decision, holdout parameters | 8.3 to 8.5 |
| `backtest/bootstrap.py` | Two-way pigeonhole bootstrap (gate), 5-day moving block (sensitivity) | 10 A3 |
| `backtest/acceptance.py` | A0 (compliance evidence, ADR-0019) and A1 to A10 with pass, fail, pending | 10 |
| `backtest/report.py` | Trade CSV (canonical, hashed), report JSON and Markdown with every reported breakdown | 10 |
| `backtest/research.py` | The pipeline: walk-forward, stress and reported scenarios, no-index-filter diagnostic, Nifty 500 benchmark, robustness, gate, report; the one-shot holdout | 8, 10 |
| `backtest/db.py` | Dataset from PostgreSQL: `kite_hist` bars adjusted on read (ADR-0016), daily bars aggregated, evidence | 8.1 |
| `backtest/store.py` | `runs` rows, config versions, holdout spent once per family (ADR-0018) | 8.5 |
| `backtest/synthetic.py` | Deterministic generated market for tests, golden runs and demos | |
| `backtest/cli.py` | `algot backtest run / research / holdout` | |

Strategies and risk import neither the broker nor the database (import-linter); the M4
engine will drive the same classes with live bars.

## Simulation order within one bar

For each minute: auto square-off from 15:25; fills of working entries, stops and pending
exits on this bar; mark-to-market; exit decisions on the bar's close (target, time, 15:10
flatten, unfilled triggered stop to the exit ladder); then strategy signals on the close,
sizing, risk checks and new entry orders that act from the next bar.

## Choices where the spec leaves room (please confirm or correct)

1. **ORB top-20 list per side configuration.** The list is built at the end of that side's
   opening range (its N) from instruments with RVOL_OR >= its k, both directions, top 20 by
   RVOL; the side then trades those whose opening range points its way. With the same N and k
   on both sides this is exactly the spec's single list; it keeps long and short runs
   independent when walk-forward picks different N or k per side.
2. **ORB first breakout only.** Only the first bar that closes beyond the range is
   evaluated. If the index, band or short-eligibility filter fails on that bar, there is no
   ORB trade in that name that day.
3. **RVOL "complete" session:** no bar with an unusable flag and at least 95% of the session's
   minutes present (360 for F&O stocks from 3 Aug to 4 Dec 2026, spec v1.1). Kite omits
   minutes without trades, so a missing minute counts as zero
   volume rather than voiding the session.
4. **Entry trade-through on later bars only.** The execution bar fills only at its open (plus
   costs) inside the limit; "fills at the limit if a later bar trades through it" is applied
   to the second bar of the TTL, literally.
5. **Stop live on the entry bar.** The protective stop can trigger on the same bar the entry
   filled (pessimistic: the bar's low may come after the open).
6. **Round-trip estimate costs the exit as a stop** (the loser's exit), for the cost floor
   and the cost-per-share in the quantity formula: 0.22% / 0.33% / 0.52% by bucket.
7. **Stress scenarios change fills and charges, not decisions.** Sizing and the cost floor
   use the base model, as the engine would.
8. **Neighbourhood smoothing** uses neighbours one grid step away along numeric tunables
   only (ORB: N, k; VWAP: beta, k_v, m) and only neighbours with >= 60 training trades.
   Stop type and target have no order, so no neighbours. Ties go to the combination closest
   to the defaults.
9. **Bootstrap lower bound** is the 2.5th percentile (lower end of the 95% percentile
   interval), the stricter reading.
10. **VWAP**: "in play" is checked when arming and again at the trigger; a touch whose 5-bar
    trigger window expires returns to ARMED; a trigger outside 10:00 to 14:00 is skipped but
    does not end the day; any other filter failure at a trigger ends the instrument's day.
11. **Partially filled triggered stop:** the remainder goes to the exit ladder on the next
    bar, priced from that bar's open with stop slippage.
12. **Exit ladder inside one minute:** its widest step is reached in 20 s, so a converted
    stop fills at the next bar's open less half-spread and stop slippage, and a target,
    time or flatten exit at the open less half-spread and marketable slippage.
13. **Band lock** is a bar with high = low at a band; no fills on it. A FIXED band comes from
    the band list; "No Band" stocks and exploratory runs use the dynamic +-10% of the
    previous close (ADR-0019).
14. **Expiry-day split** uses the rule: last Thursday, last Tuesday from September 2025,
    moved to the previous session on a holiday.
15. **A1 is pending** (not failed) while walk-forward trades are below 300 and the holdout
    has not run.

## Spec v1.3 families G1 and G2, and the F0 pre-check

Code: `strategy/v13.py` (G1 gap-and-go, G2 previous-day range breakout), registered in
`backtest/families.py` as `g1` and `g2`; `SPEC_VERSION` is "1.3". Grids: G1 36 combinations a
side, G2 18. Gate A10 is reported but not gated for these two families (spec v1.3 section 10);
ORB and VWAP keep it. Run order: `algot backtest precheck --env backtest` (F0, counts only,
`backtest/precheck.py`), then `algot backtest research --family g1|g2` for a family that
survives F0, then the one holdout only for a side that passes the walk-forward gate.

Interpretation choices (spec v1.3 is silent; **all four confirmed by Raj on 21 Dec 2026**):

1. G1 ranks all instruments that pass gap, 8% cap, RVOL_5 and "gap holds", both sides together,
   top 20 by RVOL_5, then each side keeps its own (as ORB).
2. G1 "no first-5 bar closes below the previous close" compares bar closes, not lows.
3. G2 signals on the first bar in the window with close beyond the previous extreme and
   RVOL_cum(t) >= k. A break on thin volume does not use the day; a qualifying break that then
   fails the index, band or short-eligibility filter does.
4. F0 uses the most permissive trigger values (G1 g=1%, k=2; G2 k=1), so counts are an upper
   bound; projected trades are the passing signals inside the walk-forward test windows, each
   side at its best stop type, slot limits ignored. Threshold 300 is fixed in the code.

## Spec v1.4 family ORB-T (draft, not frozen)

Code: `strategy/v14.py` (`OrbTStrategy`), registered as `orb_t` in `backtest/families.py`
(spec version "1.4", 27 combinations a side with k fixed at 2.0, A10 reported only, holdout spent under family
`orb`). It reuses ORB through a `_pre_rank_skip` hook in `strategy/orb.py`, which ORB leaves
empty, so ORB's behaviour and golden hashes do not change. New pieces:

- `InstrumentDay.sma50`, `sma50_lag10`, `cost_floor_pct`, filled by the universe builder
  (`universe.trend_averages`, 60 prior daily bars needed).
- `ExitPlan` on `EntryProposal` (quick-failure and trailing exits on closes); the runner applies
  it in `_exits_on_close` with new exit reasons `fail` and `trail`. Proposals without a plan
  behave exactly as before.
- The engine and OMS ignore `exit_plan` today. Adding it to the runtime is required before any
  paper use (spec v1.4 section 7).

No research run until Raj freezes the spec. Then, in order: the counts-only F0-T
(`algot backtest precheck --env backtest --families orb_t`, which adds plain ORB as the
calibration reference and judges the ORB-calibrated projection against 300), and only if it
passes, `algot backtest research --env backtest --family orb_t`.

## Commands

```
algot backtest run      --env backtest --family orb --side long --params n=15,k=2 --from 2024-01-01 --to 2024-06-30
algot backtest research --env backtest --family orb --completeness var/data/completeness.md
algot backtest holdout  --env backtest --family orb --report var/research/<run>/report.json --confirm-holdout
```

### Movers report (diagnostics)

```
algot backtest movers --env paper [--date 2026-12-15] [--top 10] [--out DIR]
```

Lists a session's top gainers and losers among the instruments with research candles and,
for each, the universe verdict (the spec 3.1 exclusion reason), the ORB and VWAP pullback
verdicts at the default parameters, and the sizing verdict (cost floor, width cap) where a
strategy proposed an entry. It answers "why didn't the bot trade X?" with the same universe,
strategy and sizing code as the backtest and the engine. It trades nothing, writes no `runs`
row, does not apply the day's position and loss limits, and refuses holdout sessions (the
movers of a holdout day would leak into later choices). It reads `kite_hist` candles, so
run it for day D after D's candles are backfilled (the morning after, or after a manual
backfill). Writes `movers.md` and `movers.csv` to `<out>/movers-<date>/`. The strategies'
per-instrument reasons (`describe()`) are diagnostics only; no rule reads them.

Picking movers after the close is hindsight; the report's "done by 09:30" column shows how
much of each move was already made when the default opening range closed.

`--synthetic` uses the generated market instead of the database (`--no-record` then skips
the `runs` row). `research` needs `research.data_start` and `research.d_end` in
`config/backtest.yaml`; the holdout is the six months to `d_end` and nothing but
`holdout` reads it. Outputs go to `var/research/<run id>/`.

## What needs real data (Raj)

1. Kite keys and the M2 backfill: at least 2.5 years of `kite_hist` minute candles for the
   F&O universe and Nifty 50 (28 months of pre-holdout data is the minimum for 8 two-month
   windows; 36 for three-month windows), then the completeness report.
2. Fix `research.data_start` and `research.d_end` in `config/backtest.yaml` when M3 starts
   (spec 8.1) and record them.
3. Historical F&O ban lists, ASM/GSM lists and price-band lists, loaded with the
   `algot data compliance-*` commands ([compliance.md](compliance.md), ADR-0019). Missing
   evidence fails closed: the instrument-day is excluded and gate criterion A0 stays PENDING
   until every session of the research period is covered. ASM/GSM history has no public
   archive; that choice is open for Raj (compliance.md, point 2). NSE often blocks cloud
   addresses, so the downloads run on Raj's machine or the VPS.
4. Nifty 500 point-in-time membership (`index_membership`) for the benchmark.
5. The VPS monthly bill (`research.vps_monthly_inr`) for gate A10.
6. Runtime: measured on synthetic data at about 1 ms (ORB) and 2 ms (VWAP) per
   instrument-day per parameter set. For about 180 F&O names over two years that is roughly
   2 hours (ORB) and 6 hours (VWAP) for the full grid, plus reruns; run it on the VPS or a
   local machine, not in CI.
