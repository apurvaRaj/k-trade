# ADR-014: One exit-side order per position; exits by modifying the protective stop

- Status: Accepted (7 Dec 2026)
- Source: AlgoT architecture v2.1, section 12; v2.1.1 approval addendum

## Context

Cancelling the stop and placing a separate exit lets both fill.

## Decision

Target, time stop, flatten and kill exits modify the stop into a marketable limit. Fallback if Kite cannot change order type on modify: cancel, wait for a terminal status, re-read executions, exit the remainder. Dual-exit and REVERSED states from the addendum cover the residual risk.

## Alternatives rejected

Cancel the stop, then place a new exit.

## Consequences

Removes the common race; the residual emergency-exit race is accepted and bounded.
