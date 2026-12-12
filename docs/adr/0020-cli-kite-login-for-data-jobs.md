# ADR-020: Daily Kite login from the command line for market-data jobs

- Status: Accepted for review (12 Dec 2026)
- Source: Raj's request of 12 Dec 2026 to prepare k-trade for the first real-data run

## Context

ADR-0012 keeps the Kite login manual and has the operator API callback store the day's token
encrypted in `broker_sessions`. That API and its write path are M4 work, but the market-data
jobs (backfill, record, end of day) need a token now.

## Decision

`algot kite login` prints Kite's login address. The operator logs in on Zerodha's page and
pastes the address they are redirected to. The command exchanges the one-time request token
and writes `ALGOT_KITE_ACCESS_TOKEN` to an env file that only its owner can read. Jobs read it
from the environment like every other secret. The token is never printed or logged.

## Alternatives rejected

- Copying the token by hand: needs a separate checksum calculation and puts the token on screen.
- Building the ADR-0012 callback first: it needs the operator API and its database grants (M4).

## Consequences

ADR-0012 still holds: the login is manual and no password or TOTP is stored. Until M4 the
token is in a file instead of encrypted in `broker_sessions`, protected by file permissions
and by expiring at 6 AM. M4 decides whether this command stays once the callback exists.
