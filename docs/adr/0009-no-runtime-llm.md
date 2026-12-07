# ADR-009: No LLM in the runtime

- Status: Accepted (7 Dec 2026)
- Source: AlgoT architecture v2.1, section 12; v2.1.1 approval addendum

## Context

The directive requires deterministic risk that AI cannot bypass.

## Decision

No LLM in signal, risk or order execution. AI assists with code and research notes only, and its code passes the same review, typing and test gates.

## Alternatives rejected

LLM signal filters or order approval.

## Consequences

Determinism and testability.
