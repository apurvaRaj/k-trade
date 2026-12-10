# ADR-017: Point-in-time F&O membership keyed by the company's latest NSE symbol

- Status: Accepted (Raj, 10 Dec 2026; amended the same day with his review answers). Changes
  the fo_membership table from M1.
- Source: addendum P0-08 (filter evidence), architecture R-03 (survivorship); Raj's answers on
  PR #4.

## Context

M1 keyed `fo_membership` by Kite `instrument_token`. Membership evidence comes from NSE F&O
bhavcopies, which name symbols. Stocks that were F&O members and have since been delisted
or merged have no Kite instrument, so they could not be stored, and the survivorship part of
the completeness report could not count them. Keying by the raw symbol has its own fault: a
renamed company (ZOMATO to ETERNAL, for example) would show up as two members.

Raj asked for the key to be ISIN, or at least for a symbol-change map from NSE's published
list. ISIN does not work as the key here:

- Kite's instrument dump has no ISIN, and neither does the legacy F&O bhavcopy (to July 2024);
  the UDiFF F&O file has an ISIN column that is not filled for stock futures.
- An Indian equity ISIN changes when the face value is split (the serial digits change), so
  ISIN would break one company into two at every split, which is more common than a rename.

## Decision

- Delisted members are kept: `instrument_token` is nullable and NULL means no Kite instrument.
- NSE's symbol-change list is loaded into `symbol_changes` (`algot data symbol-changes`,
  from a saved CSV or downloaded from NSE archives; each download is kept under
  `var/data/reference/`).
- Before periods are built, each bhavcopy symbol is resolved point-in-time to the company's
  latest symbol: a symbol seen on day d follows a change that applies on or after d, then
  the new symbol follows changes after that. Reused symbols are therefore not merged with
  the company that used them before. `fo_membership.tradingsymbol` holds that latest symbol,
  and the token is looked up from it (Kite keeps the same token across a rename).
- Corporate actions filed under an old symbol are resolved the same way before mapping.
- Periods are rebuilt from all bhavcopy evidence on each load; a trading day with no
  bhavcopy splits a period, so membership on that day is not established and the
  instrument-day is excluded, never assumed. The rebuild event lists the renames applied.

## Consequences

A rename stays one member with one continuous period. `symbol-changes` must run before
`fo-membership`, and again when NSE adds renames (re-running `fo-membership` applies them).
Symbols that still have no Kite instrument after resolution are delisted or merged names and
appear in the survivorship table. If NSE's list misses a rename, it shows up as one unmapped
symbol plus one new member; the unmapped list is the place to look. The column layout of
NSE's file was not checked against a live download in M2 (the archive host was not reachable
from the build environment); the parser reads both the headed and the bare layout and the
first real-data run checks it.
