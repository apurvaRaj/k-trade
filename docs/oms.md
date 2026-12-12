# M4 trading engine (paper): OMS, paper broker, runtime risk

M4 is built in three pull requests (plan approved by Raj on 12 Dec 2026):

| Part | Content | Status |
|---|---|---|
| M4a | Broker order interface, paper broker, OMS (order state, entries, stops, exits, sync), runtime pre-trade risk, venture-stop latch, daily ledger, migration 0005, ADR-0020/0021 | This PR |
| M4b | Engine loop: ticks -> bars -> strategies -> risk -> OMS; time exits, flatten, day-end escalation; replay and synthetic price sources | Next |
| M4c | Breakers, kill switch via `commands` and CLI, alerts outbox, reconciliation (start-up, every minute, end of day), rate limiter, remaining M4 traceability rows | After M4b |

**Nothing in M4 can place a real order.** The only `OrderBroker` implementation is the paper
broker, which has no network code (ADR-0020).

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
- Stops that used `oms.modify_soft_cap` (20) modifications are replaced (ADR-0021).
- The venture-stop latch is an append-only `events` row (`VENTURE_STOP_LATCHED`), scoped by
  mode, so it survives restarts and the engine cannot clear it.
- Paper and live P&L are kept apart (`total_net_pnl` by run mode; `daily_ledger` by mode).

## Session close and the closing auction

Kite data shows F&O stocks' continuous session ended at 15:15 from 3 Aug to 4 Dec 2026 and at
15:30 before and from 7 Dec 2026. Paper trading runs from now on, so the frozen times
(flatten from 15:10, alert at 15:15) still fit. M4b reads each day's close from the trading
calendar and refuses to trade a day whose continuous session ends before 15:20, with an
alert, rather than moving frozen times (that would need spec v1.1).

## Please confirm

1. **Paper venture stop.** Paper P&L is kept apart from live P&L. The paper engine computes
   its own latch from paper losses plus running costs (scope `paper`), so the latch path is
   exercised in M6. Real money is never counted from paper results.
2. **Charges per execution.** Estimated charges are computed per execution with the
   `zerodha-eq-intraday-2026-12` model. Brokerage is per order (capped at Rs 20), so a
   partially filled order is charged slightly more than Kite would (pessimistic).
3. **Soft cap 20** before a stop is replaced (ADR-0021), leaving 5 modifications for the
   exit ladder's four steps plus the conversion into a limit.
4. **Paper fills without circuit locks.** The tick stream has no price bands, so the paper
   broker does not refuse fills at a band; entries at a band are already refused by the
   strategies' band check.
5. **Telegram and API kill switch in M5**, CLI kill switch in M4c.
6. **Raw tick recording off in paper** until Zerodha answers on data storage.
