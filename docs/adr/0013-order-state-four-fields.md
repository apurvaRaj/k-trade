# ADR-013: Order state as four fields

- Status: Accepted (7 Dec 2026)
- Source: AlgoT architecture v2.1, section 12; v2.1.1 approval addendum

## Context

A single linear state machine needs a state for every combination of partial fill, cancel and modify outcome.

## Decision

Each order has submission, broker_status, filled_qty and pending_action (with pending_outcome). Remaining quantity is derived. The orders table has these columns and CHECK constraints from M1; the update function is built in M4.

## Alternatives rejected

One linear state machine; five or more fields.

## Consequences

Covers partial-then-cancel, modify rejection and unknown cancel outcomes without combinatorial states.
