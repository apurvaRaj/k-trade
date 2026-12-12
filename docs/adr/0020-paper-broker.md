# ADR-020: Paper trading through a PaperBroker behind the broker order interface

- Status: Accepted for review (12 Dec 2026, M4)
- Source: M4 plan approved by Raj on 12 Dec 2026 (three PRs); ADR-0008 (one code path);
  hard rule 1 (no live orders before M5 and M6)

## Context

M4 must run strategies, risk and the OMS on live prices with simulated orders, and save
P&L, without any possibility of a real order. Zerodha has not yet answered questions on
paper trading, storing market data and servers outside India, so M4 must not depend on
those answers.

## Decision

1. The OMS talks to a broker only through `algot.broker.orders.OrderBroker` (place, modify,
   cancel, orders, trades, net positions). Errors say what may be concluded:
   `BrokerRejected` and `BrokerUnavailable` (nothing changed) and `OutcomeUnknown` (treat as
   live and look up by tag, ADR-0006). A call timeout is `OutcomeUnknown`.
2. M4 ships one implementation, `algot.broker.paper.PaperBroker`: an in-process exchange
   simulator fed by ticks (Kite WebSocket, a replayed recording or synthetic ticks). It has
   no network code. **No Kite order adapter exists in M4**; it is built for M6
   (`broker_test` mode) behind the same interface.
3. Paper fills are pessimistic: an order never fills on the tick current when it was placed;
   it takes at most `paper.volume_cap_pct` (10%) of the volume traded on each later tick;
   buys fill at the best ask (or last price plus `paper.slippage_ticks`) only at or under
   their limit, sells mirror it; SL orders trigger on the last price and then work as limits.
   Circuit locks are not simulated per tick (bands are not in the tick stream); entries at
   a band are already refused by the strategies' band check.
4. Paper broker ids carry a per-session prefix so they stay unique in `orders` across
   restarts and days.
5. Raw tick recording stays **off** in paper (`paper.record_ticks: false`) until Zerodha
   answers; only bars, signals, simulated orders, executions and P&L are stored, in the
   PostgreSQL database on the Mumbai server.

## Alternatives rejected

- Reusing the M3 bar-level SimBroker: it works on closed bars and cannot exercise order
  timing, partial fills, modifies or unknown outcomes.
- A Kite order adapter switched off by config: a config flag would be the only thing between
  paper and a real order.

## Consequences

The OMS, risk and persistence code that paper trading exercises is the code live trading
will use. Paper fills are rougher than a real book (no queue position, no depth beyond the
best price), which M6's cost-model calibration measures.
