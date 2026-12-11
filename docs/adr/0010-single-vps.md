# ADR-010: Single Mumbai VPS, Docker Compose, systemd, Tailscale, no public ports

- Status: Accepted (7 Dec 2026)
- Source: AlgoT architecture v2.1, section 12; v2.1.1 approval addendum

## Context

Order placement needs a registered static IP; running costs count toward the Rs 25,000 venture stop.

## Decision

One VPS in Mumbai with a static IPv4, Docker Compose for the stack, systemd to keep it up, Tailscale for access. Subject to Zerodha's written confirmation in M5.

## Alternatives rejected

Kubernetes; managed cloud services; a home machine.

## Consequences

Low cost. Broker-side stops protect positions if the host fails; rebuild target under 2 hours.
