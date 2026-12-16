# M4 trading engine (paper): OMS, paper broker, runtime risk

M4 is built in three pull requests (plan approved by Raj on 12 Dec 2026):

| Part | Content | Status |
|---|---|---|
| M4a | Broker order interface, paper broker, OMS (order state, entries, stops, exits, sync), runtime pre-trade risk, venture-stop latch, daily ledger, migration 0005, ADR-0021/0022 | Merged (PR #22) |
| M4b | Trading session: ticks -> bars -> strategies -> risk -> OMS; target, time and flatten exits with the exit ladder; day-end escalation; session close from the calendar; replay of synthetic or recorded prices (`algot paper replay`) | Merged (PR #24) |
| M4c | Live feed in `algot engine --env paper` (scheduled daily session), breakers, kill switch via `commands` and CLI, alerts sender, reconciliation (start-up, every minute, end of day), rate limiter, M4 traceability rows, ADR-0023 | This PR |

**Nothing in M4 can place a real order.** The only `OrderBroker` implementations are the paper
broker, which has no network code (ADR-0021), and the rate-limiting wrapper around it.
`tests/unit/test_no_real_orders.py` fails CI if a Kite order endpoint, the `kiteconnect` SDK
or network code in the order path appears.

## Components (M4a)

| Module | What it does |
|---|---|
| `broker/orders.py` | `OrderBroker` protocol, request and snapshot types, and errors that say what may be concluded (`BrokerRejected`, `BrokerUnavailable`, `OutcomeUnknown`) |
| `broker/paper.py` | `PaperBroker`: pessimistic fills from ticks (latency of one tick, 10% of traded volume, best bid/ask or last price plus slippage, SL trigger then limit), Kite's 25-modification cap |
| `oms/ids.py` | Deterministic tags = client order ids (ADR-0006): entries from strategy version, instrument and signal bar; later orders from position, leg and exit sequence |
| `oms/state.py` | The four order fields as pure transitions (ADR-0013); UNKNOWN is live |
| `oms/positions.py` | Position from signed executions: average cost, partial exits, crossing zero |
| `oms/store.py` | Order intent before the broker call, transitions with an order event and optimistic locking, executions once per trade id, exposure, venture latch, daily ledger |
| `oms/manager.py` | `OrderManager`: open an entry, resize and move the stop, exit by modifying the stop, flatten, sync with the broker |
| `risk/pretrade.py` | Runtime pre-trade check: venture latch, UNKNOWN orders, reconciliation, foreign positions, stale data, breakers, daily loss, losing streak, positions, orders per day, order, position and gross notional; hard ceilings re-checked |

## Trading session (M4b)

`engine/session.py` runs one day. Per closed minute it first checks exits on the bar close
(flatten from 15:10, the strategy's time exit, a target closed beyond), as the backtester
does, then asks the strategies for entries. Each proposal is recorded as a signal and a risk
decision, approved or not: one per family and instrument per day, inside the entry window
(09:20 to 14:45), sized by spec 4.5, then the runtime pre-trade check.

Exits use the exit ladder (addendum P0-01): a marketable limit at 0.25% through the last
price, stepping to 0.5%, 1% and 2% every 5 seconds, then the circuit band. From 15:10 every
position is exited. A position still open at 15:15 writes `DAY_END_OPEN_POSITION`, a
CRITICAL alert in the outbox and `NEXT_SESSION_BLOCKED`. The next session of that mode then
refuses entries until an operator clear writes `NEXT_SESSION_UNBLOCKED` (the clear command
comes in M4c).

`engine/replay.py` drives the session with a simulated clock from synthetic ticks (four per
bar plus a 09:08 pre-open tick that sets the volume baseline) or from a tick file recorded
by `algot data record`:

```bash
uv run algot paper replay --env paper --synthetic --day-index 21          # *_test/*_scratch DB only
uv run algot paper replay --env paper --recording var/data/ticks/FILE --day 2026-12-14
```

Replays are `backtest`-mode runs with their run id salted into entry tags. They never touch
the paper ledger, the paper venture stop or a paper session's identities.

## Paper engine operations (M4c, ADR-0023)

`algot engine --env paper` now trades every trading day on the live Kite feed, with the
paper broker, until stopped:

| Time (IST) | What happens |
|---|---|
| any time | operator commands polled every second (`algot ops ...`) |
| 09:00 (`universe_build`) | plan the day from the calendar's F&O close; read today's Kite token (from `paper.kite_session_file`, default `var/kite/kite-token.env`, else `ALGOT_KITE_ACCESS_TOKEN`); build the universe (fail closed); find or create the run `paper session YYYY-MM-DD` |
| before entries | start-up reconciliation; entries are refused as `unreconciled` until it has run |
| session | feed -> bounded queue -> one loop: ticks, 1-second clock (bars, exits, ladder, breakers), commands, reconciliation every 60 s |
| close + 3 s | ledger, `SESSION_END`, live-bar summary, end-of-day reconciliation, run COMPLETED, `PAPER_DAY_END` alert |

No Kite login from today (the token file must be newer than 06:00 IST) raises a CRITICAL
alert and the engine keeps checking every minute until the entry window ends; then the day
is refused. A day that does not fit the frozen times, or has an empty universe, is refused
with an alert. A refused login during the session alerts and ends the feed; entries then
stop on stale data while exits keep running on the clock.

Tick recording is on (`paper.record_ticks: true`, point 6). It writes gzipped NDJSON to
`data/ticks/` (the engine mounts `$ALGOT_HOST_DIR/data` read-write), stops with a CRITICAL alert
when free disk is under `paper.record_min_free_gb`, and never stops trading (docs/deploy.md).

In Docker the `engine` service gets `ALGOT_KITE_API_KEY` from `$ALGOT_HOST_DIR/kite-api-key.env`
and reads the token file from the read-only `kite/` mount; the day's data is loaded by
`deploy/preopen.sh` from systemd before 09:00 (docs/marketdata.md, "Every trading
morning").

### Operator commands

```bash
uv run algot ops status  --env paper                 # block, breakers, last commands, last reconciliation, unsent alerts
uv run algot ops kill    --env paper --reason "..."  # exit everything; no entries today; next session blocked
uv run algot ops flatten --env paper                 # exit everything; pause entries
uv run algot ops pause   --env paper                 # no new entries; positions keep stops and exits
uv run algot ops resume  --env paper                 # entries again (not after kill); clears a mismatch after a clean reconciliation
uv run algot ops unblock --env paper --reason "..."  # clear a block from an earlier day (kill or day-end escalation)
```

Each inserts a `commands` row; the engine applies it within a second and writes
`COMMAND_DONE` / `COMMAND_REJECTED` / `COMMAND_FAILED`. Add `--wait 5` to print the result.
With no session running, `kill` blocks the next session and `unblock` clears a block; the
others are rejected. Telegram and the API write the same rows in M5.

### Breakers

| Breaker | Trips | Clears |
|---|---|---|
| `daily_loss` | realised + open mark-to-market <= -Rs 1,500 | next session |
| `consecutive_losses` | 3 losing trades in a row today | next session |
| `max_orders` | 40 order rows today | next session |
| `stale_data` | no tick for 30 s while the market is open | when ticks return |
| `unknown_order` | an order UNKNOWN for 60 s | when no order is UNKNOWN |
| `mismatch` | a reconciliation mismatch | operator `resume` after a clean reconciliation |
| `foreign_positions` | a position or order AlgoT did not place | a clean reconciliation |
| `queue_overflow` | the event queue was full and a feed event was dropped | next session |

Every trip writes `BREAKER_TRIPPED` with an alert (CRITICAL for loss, mismatch, UNKNOWN,
foreign and overflow; WARNING otherwise); clears write `BREAKER_CLEARED`. Latching trips,
kill and pause are restored if the engine restarts the same day.

### Reconciliation

Start-up, every minute and end of day: sync first, then compare broker net positions, orders
and fills with the database, and each position with its executions. CLEAN, RESOLVED (the
sync recorded something the engine had missed) or MISMATCH (event, CRITICAL alert,
`mismatch` breaker). In paper the broker is the paper exchange, so a mismatch means an
engine bug; the same code reconciles against Kite in M6.

### Restart

A restart during the session resumes the day's run: the paper exchange is rebuilt from the
run's orders and executions, open positions and the one-try-a-day keys are restored, and the
strategies are warmed up from today's stored live bars. An intent still PENDING_SUBMIT that
the rebuilt exchange does not know becomes UNKNOWN (`RESTART_UNRESOLVED`): it blocks entries
for the rest of that day and is never placed again (ADR-0006). Exit code 7 means the trading
service failed; systemd restarts the engine.

### Alerts and rate limits

Alerts are written with their cause in one transaction and sent by a separate task:
Telegram when `ALGOT_TELEGRAM_BOT_TOKEN` and `alerts.telegram_chat_id` are set, otherwise the
engine log. Retries back off from 5 s, doubling, up to 15 min, and stop after 10 attempts
(FAILED). Every broker call goes through sliding-window limits: 8 order calls a second (code
ceiling 9) and 180 a minute, 8 reads a second.

## Rules the code keeps

- An order row (PENDING_SUBMIT) and its INTENT event commit before the broker call (NFR-01).
  That row is the risk reservation (ADR-0015).
- Every broker order call goes through the engine's lock gate and a timeout. A timeout is an
  unknown outcome: the order stays live and is looked up by tag; an entry is never placed
  again for the same signal (ADR-0006).
- One live exit-side order per position, enforced by a partial unique index (ADR-0014).
- Partial entry fills resize the stop. Exits modify the stop into a marketable limit. With no
  stop, or a stop that used all 25 modifications, a FLATTEN order is placed after the old
  order is cancelled.
- Stops that used `oms.modify_soft_cap` (20) modifications are replaced (ADR-0022).
- The venture-stop latch is an append-only `events` row (`VENTURE_STOP_LATCHED`), scoped by
  mode, so it survives restarts and the engine cannot clear it.
- Paper and live P&L are kept apart (`total_net_pnl` by run mode; `daily_ledger` by mode).
- Paper and live run the same code and config; only the order broker differs (see "Paper and
  live parity").

## Paper and live parity

Raj's rule (13 Dec 2026, ADR-0008, CLAUDE.md hard rule 11): paper trading is live trading with
simulated order placement. `algot engine --env paper` and `--env live` run the same
`TradingDaemon`: calendar and session plan, Kite login check, universe and compliance
evidence, strategies, sizing, pre-trade risk, OMS, exits and the exit ladder, breakers, kill
switch and operator commands, alerts, reconciliation and the day-end routine. The mode only
labels runs (`<mode> session YYYY-MM-DD`), events, the ledger and the venture latch, and picks
the order broker in `TradingDaemon._check_order_broker`. Live has no order broker before M6,
so a live day is refused there with an alert before a run is created; nothing else differs.
`config/paper.yaml` and `config/live.yaml` stay empty. `tests/unit/test_paper_live_parity.py`
fails CI on a mode-specific config key or a new branch on the mode outside that function.

**F&O membership on day D is the previous session's NSE list** (point 17 of PR #27's list,
approved by Raj on 13 Dec 2026). D's bhavcopy exists only after D's close, so the morning
universe uses P's list, the newest known before 09:15. One rule for paper and live:
`engine.daily.db_universe` builds `DbDataset(..., fo_membership_from_previous_session=True)`.
No previous session in range gives no evidence (fail closed). Research backtests use the same
rule since spec v1.2 (point P3 below).

### What still differs, and how each could close

| # | Difference | Why | Proposal |
|---|---|---|---|
| D1 | Order placement and fills are simulated (`PaperBroker`: fills from ticks, 10% volume cap, 1-tick slippage without depth, no queue position) | The only intended difference; no Kite order adapter before M6 | Keep. M6 broker-execution acceptance compares paper fills with Kite fills on the same days |
| D2 | Fill and order-update delivery: paper fills arrive in-process (`session.on_feed` feeds ticks to the paper exchange, then `oms.sync`); live fills will come from Kite's order updates | Follows from D1 | M6: the Kite adapter drives the same `oms.sync`; the paper tick hook becomes the order-update hook. No OMS change |
| D3 | **Closed.** The paper broker gets the day's band prices from the universe, rejects orders priced outside the band and fills nothing while the last price sits on a band limit, as SimBroker does | Ticks carry no bands | Done (P6) |
| D4 | **Partly closed.** The paper broker rejects an order that would raise open notional plus working entries above `capital_inr` x leverage (1x), with Kite's "Insufficient funds" wording; exits need no margin. RMS, MIS block and freeze quantity rejects remain uncovered in paper (FakeBroker tests cover the OMS reject path) | Paper accepted every valid order | Rest stays open |
| D5 | Separate venture latch and ledger per mode (point 1) | Paper losses must never count against real money | Keep (P1). The code path is the same; only the scope label differs |
| D6 | Restart with an unresolved intent (point 13): the paper exchange is rebuilt from the database, so an unsent intent stays UNKNOWN for the day; live will look it up by tag in Kite's order book | Follows from D1; the OMS lookup-by-tag code is shared | Keep (fails closed) |
| D7 | Live refuses each day before M6 | No live order broker | Closes at M6 with the Kite adapter, behind hard rules 1 and 2 |
| D8 | The Kite token file setting sits under `paper:` (`paper.kite_session_file`) though live reads it too | Historical name | Closable: move to a neutral `kite:` section together with PR #27's deploy docs (P5) |
| D9 | A-EXIT-PRICING, A-DUAL-EXIT and A-INCIDENT are built (`oms/exit_pricing.py`, `oms/incident.py`; see "Exit safety (D9)") | Not mode-specific: shared OMS and reconciliation code missing for both modes | Build in one follow-up before the M4 gate, tested on the paper broker plus FakeBroker scenarios (stale depth and LTP, REVERSED within 5 s, two clean reconciliations 5 s apart) |

`algot paper replay` records `backtest`-mode runs on a simulated clock; it is a test tool,
not a paper/live difference.

### Please confirm (parity)

- P1. **Venture latch and ledger stay separate per mode** (D5), rather than paper and live
  sharing one latch.
- P2. **Kite morning cross-check of the F&O list** (optional, not approved): compare P's NSE
  list with the morning Kite instrument master and alert on a difference. Not built.
- P3. **Align research backtests to the previous-session F&O rule: done** (spec v1.2,
  approved by Raj 13 Dec 2026, "approve v1.2"). `algot backtest` passes
  `fo_membership_from_previous_session=True`.
- P4. **Live refuses each day with an alert until M6** (D7), instead of starting no trading
  service at all as before.
- P5. **Move `paper.kite_session_file` to a `kite:` section** (D8), after PR #27 merges.
- P6. **Close D3 and D4 in the paper broker** (band refusal, 1x margin check) as a small
  follow-up.

## Exit safety (D9)

Shared by paper and live (rule 11); no migration (incidents are append-only `events`).

- **Exit pricing** (A-EXIT-PRICING): see point 9.
- **Dual exit** (A-DUAL-EXIT): when two exit-side orders both fill, the position's net quantity
  crosses zero and its state is REVERSED. While an exit or an incident is open the session
  syncs with the broker every second, so the reversal is seen within 5 s. The same pass
  cancels any wrong-way exit order and places an `EXCESS_FLATTEN` order sized from the
  broker's net quantity for the instrument, at the circuit band inside it (marketable), so the
  flatten goes out within 1 s of detection. `EXCESS_FLATTEN` sits outside the one-live-exit
  index (as it is meant to coexist with the old order). After 3 excess orders on one position
  an `INCIDENT_NEEDS_OPERATOR` CRITICAL alert asks for manual action. An exit order whose
  cancel outcome is UNKNOWN puts the position in DUAL_EXIT_RISK: no second exit is placed until
  a broker snapshot settles it.
- **Incident** (A-INCIDENT): REVERSED, STOP_UNKNOWN and DUAL_EXIT_RISK open an incident
  (`INCIDENT_OPENED`, CRITICAL alert). While one is open, entries are refused
  (`incident_open`) and exits are sized from the broker's net quantity, not our books
  (`SIZED_FROM_BROKER`). It closes only after two CLEAN reconciliations at least 5 s apart
  with the position resolved (`INCIDENT_RECON`, `INCIDENT_CLOSED`); the engine reconciles
  every 5 s while an incident is open. A restart rebuilds open incidents and their progress
  from those events.
- **Audit never blocks trading** (`oms/audit.py`): audit writes use their own transaction and
  any failure is logged and swallowed. The in-memory incident book, not the audit row, is
  what trading acts on.

Please confirm (D9): the excess flatten uses the circuit band as its limit (marketable, like a
market order); 3 excess attempts before the operator is called; entries stay blocked until
the incident closes (about 10 s after the position is flat, at the earliest).

## Session close and the closing auction

Kite data shows F&O stocks' continuous session ended at 15:15 from 3 Aug to 4 Dec 2026 and at
15:30 before and from 7 Dec 2026. Paper trading runs from now on, so the frozen times
(flatten from 15:10, alert at 15:15) still fit. `plan_session` takes the day's F&O close
from the NSE calendar (`NseCalendar.day(d, "FO")`, PR #21) and refuses a day whose
continuous session ends before 15:20, rather than moving frozen times (that would need spec
v1.1).

## Please confirm

1. **Paper venture stop.** Paper P&L is kept apart from live P&L. The paper engine computes
   its own latch from paper losses plus running costs (scope `paper`), so the latch path is
   exercised in M6. Real money is never counted from paper results.
2. **Charges per execution.** Estimated charges are computed per execution with the
   `zerodha-eq-intraday-2026-12` model. Brokerage is per order (capped at Rs 20), so a
   partially filled order is charged slightly more than Kite would (pessimistic).
3. **Soft cap 20** before a stop is replaced (ADR-0022), leaving 5 modifications for the
   exit ladder's four steps plus the conversion into a limit.
4. **Paper fills without circuit locks.** The tick stream has no price bands, so the paper
   broker does not refuse fills at a band; entries at a band are already refused by the
   strategies' band check.
5. **Telegram and API kill switch in M5**, CLI kill switch in M4c.
6. **Raw tick recording on** (`paper.record_ticks: true` in `config/base.yaml` only, rule 11), by Mona Lisa's decision on 13 Dec 2026 ("everything should be recorded and auditable", answered Yes on the card "Switch tick recording on in PR 35, accepting Zerodha's data-storage risk?"). Merging PR 35 switches it on without Zerodha's confirmation. ADR-0021 point 5 (recording off) is superseded by this decision. Zerodha's live-trading confirmations stay in M5.
7. **Paper parameters.** Until research picks a parameter set, paper sessions use each
   family's frozen default parameters.
8. **Pre-trade per-position cap.** The Rs 33,333 per-position cap is applied by sizing at the
   reference price (spec 4.5), as in the backtester. Pre-trade checks the Rs 1L order
   ceiling and 1x gross exposure at the limit price, but does not repeat the per-position cap,
   because the 0.1% entry chase would push every full-size entry just over it.
9. **Exit ladder timing.** Steps are 5 s apart and end at the circuit band. Each step is an
   offset from the best bid (sell) or ask (buy) while the depth is at most 2 s old, else from
   the last price while it is at most 5 s old (`oms/exit_pricing.py`, A-EXIT-PRICING). Every
   ladder price is held inside a FIXED band (`engine.bands.band_limit`, rounded inward to the
   tick); a DYNAMIC (No Band) stock has no hard limit, so its estimated band only prices the
   last step and never clamps or rejects. With neither fresh the exit waits for a fresh quote;
   after `escalate_seconds` (30) it goes to the band price. Each price is audited as an
   `EXIT_PRICE` event; a failed audit write is logged and never blocks the exit. **Changed
   in D9:** earlier, a stale price waited indefinitely. Please confirm the 30 s escalation.
   A rejected modify of the exit order now cancels it and places a fresh exit order at the
   same price (still one exit-side order); an UNKNOWN modify waits for the next sync.

M4c (this PR):

10. **Kill also blocks the next session** until `algot ops unblock`, and `resume` cannot undo
    a kill on the same day. The alternative is a kill that lasts only for the day.
11. **Paper day boundaries.** The engine starts the day at 09:00 IST (`universe_build`) and
    waits for a Kite login from today until 14:45; no login by then refuses the day.
12. **Rate limits** of 8 order calls a second (ceiling 9 in code) and 180 a minute, against
    Kite's published 10 and 200. Kite also caps orders per day (3,000); the 40-orders breaker
    is far below it.
13. **Restart with an unresolved intent.** In paper, an intent the engine committed but may
    not have sent before a crash becomes UNKNOWN and blocks entries for the rest of that day
    (fail closed), rather than being declared never-sent.
14. **Telegram chat id** goes in `alerts.telegram_chat_id` (config, not a secret); the bot
    token stays in `ALGOT_TELEGRAM_BOT_TOKEN`. Until both are set, alerts only go to the log.
15. **Live 1-minute bars** built by the paper engine are stored as `source = 'live'` (raw
    ticks stay off). They feed the restart warm-up and the M6 replay-equals-live check.
16. **M4 rows still `planned`** (follow-up PR before the M4 gate): FR-02 (universe), FR-06 and
    FR-07 (many signals on one bar), FR-08 (late fill after a cancel), NFR-03 (latency replay
    at 50x), NFR-09 (correlation id bar to fill), A-ONE-EXIT-ORDER (stop fills during a target
    modify), (A-EXIT-PRICING, A-DUAL-EXIT and A-INCIDENT were built in D9.) `Current milestone` in the traceability matrix stays at M1.
17. **F&O membership on the live day.** Membership comes from F&O bhavcopies, and day D's
    bhavcopy exists only after D's close. In the morning the newest period ends at P (the
    previous session), so `DbDataset.evidence` gives `fo_member = False` for D and the
    acceptance universe drops every stock: the engine would refuse every day as "empty
    universe". **Approved by Raj on 13 Dec 2026:** membership on D is the previous session's
    NSE list, the same rule for paper and live. Implemented in PR #29 and approved by Raj on
    13 Dec 2026; the engine no longer refuses days for this reason.
18. **Pre-open data runs from systemd** (`deploy/systemd/`): the NSE part at 08:35 IST, the
    Kite part when the token file changes. Two things to know: (a) a failed step shows only
    in the journal and as a failed unit, not as a Telegram alert; (b) **closed 16 Dec 2026:**
    a login after about 08:58 let the engine build the universe while the Kite part was still
    loading P's candles (on 16 Dec, 82 stocks instead of about 180). The engine now waits for
    the `backfill` `PREOPEN_STEP` event before the universe build, checking every 5 s for up to
    10 minutes. If the load failed or runs out of time it
    raises a `HISTORY_NOT_LOADED` warning and starts anyway, excluding the stocks without
    candles. A mid-session restart never waits. A late login still misses the morning's bars.
