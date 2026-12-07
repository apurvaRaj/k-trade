# ADR-017: Point-in-time F&O membership keyed by NSE symbol

- Status: Accepted for review (7 Dec 2026, M2). Changes the fo_membership table from M1.
- Source: addendum P0-08 (filter evidence), architecture R-03 (survivorship)

## Context

M1 keyed `fo_membership` by Kite `instrument_token`. Membership evidence comes from NSE F&O
bhavcopies, which name symbols. Stocks that were F&O members and have since been delisted
or merged have no Kite instrument, so they could not be stored, and the survivorship part of
the completeness report could not count them.

## Decision

`fo_membership` gets a `tradingsymbol` column (no overlapping periods per symbol, exclusion
constraint) and `instrument_token` becomes nullable: NULL means no Kite instrument. Periods
are rebuilt from all bhavcopy evidence on each load; a trading day with no bhavcopy splits a
period, so membership on that day is not established and the instrument-day is excluded,
never assumed. Symbols are mapped to the current instrument master; historical renames are
not resolved automatically and show up as unmapped symbols.

## Consequences

The completeness report counts point-in-time members with full, partial and no history. A
renamed stock appears twice (old symbol unmapped, new symbol mapped) until a rename map is
added, which is only needed if the unmapped list shows it matters.
