# ADR-021: Kite's 25-modification cap: count, keep headroom, replace the stop

- Status: Accepted for review (12 Dec 2026, M4)
- Source: Kite Connect order API (at most 25 modifications per order); ADR-0014; M4 plan
  approved by Raj on 12 Dec 2026

## Context

ADR-0014 exits by modifying the protective stop. A stop is also modified when partial entry
fills change the position size, and when the stop moves. Kite refuses the 26th modification
of an order, which could leave a position unable to exit by modification at the worst time.

## Decision

1. `orders.modify_count` counts modifications. It is incremented when a modify is *sent*,
   because an unknown outcome may still have used one; a broker snapshot can only raise it.
   The database caps it at 25 (CHECK) and the code ceiling is `HARD_MAX_MODIFICATIONS = 25`.
2. Moving or resizing a stop that has used `oms.modify_soft_cap` modifications (default 20,
   config must be below 25) cancels it, waits for the cancel, re-reads executions and places
   a new stop with the next `exit_seq`. The remaining headroom (5) covers the exit ladder's
   four steps plus the conversion into a limit.
3. An exit on an order that has used all 25 cancels it and places a FLATTEN order once the
   cancel is confirmed.
4. At most one live exit-side order (STOP, FLATTEN, EMERGENCY_EXIT) exists per position,
   enforced by the partial unique index `uq_orders_one_live_exit_per_position`.
   A replacement is placed only after the old order is terminal, so the position is briefly
   unprotected (state UNPROTECTED) rather than doubly protected.
5. The paper broker enforces the same cap, so paper exercises the same path.

## Alternatives rejected

- Ignore the cap: the 26th modify fails during an exit.
- Place the replacement before cancelling the old stop: both could fill.

## Consequences

A long-lived position with many stop moves gets a new stop order every 20 modifications,
with a short unprotected gap at each replacement.
