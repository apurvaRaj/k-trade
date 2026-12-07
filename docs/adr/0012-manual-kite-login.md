# ADR-012: Manual daily Kite login through the operator API callback

- Status: Accepted (7 Dec 2026)
- Source: AlgoT architecture v2.1, section 12; v2.1.1 approval addendum

## Context

Kite access tokens expire daily.

## Decision

Raj logs in each morning; the callback stores the token encrypted in broker_sessions. No stored password or TOTP on the server.

## Alternatives rejected

Automated login with stored password and TOTP.

## Consequences

Keeps the most powerful credentials off the server. A missed login means no trading that day, which is safe. Open point for M4: the API role currently has insert rights on commands only, so the callback's write path is decided in M4.
