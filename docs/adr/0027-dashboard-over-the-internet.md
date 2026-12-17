# ADR-027: Dashboard over the internet through nginx, Let's Encrypt and a login

- Status: Accepted for review (17 Dec 2026)
- Amends: ADR-0024 decision 4 ("no public port; network position is the only authentication")
  and, for the dashboard only, ADR-0010's "no public ports"
- Source: Raj, 17 Dec 2026: "Get a free domain and letsencypt ngoni setup", after asking why
  the dashboard cannot simply sit behind Let's Encrypt and an nginx reverse proxy

## Context

The dashboard (ADR-0024) is reachable only through an SSH tunnel, which needs the laptop.
Raj wants it in a plain browser, phone included. Tailscale was offered (no public port, but
an app on every device) and declined in favour of a normal web address.

## Decision

1. **Public name.** A free DuckDNS subdomain pointed at the server's Elastic IP, set once by
   Raj in DuckDNS's web page. The IP does not change, so no updater and no DuckDNS token is
   stored on the server.
2. **nginx on the host** in front of the dashboard, which stays bound to 127.0.0.1:8080 with
   its read-only filesystem and SELECT-only database role. nginx config and installer are in
   `deploy/nginx/`.
3. **TLS from Let's Encrypt** with the HTTP challenge on port 80. Port 80 answers only the
   challenge and a redirect to HTTPS; certbot's packaged timer renews and reloads nginx. No
   e-mail address is registered (no personal data leaves the server).
4. **A login in front.** Basic auth over TLS, bcrypt, one user, a random 24-character password
   created on the server, kept root-only and sent once to Raj's own Telegram chat (never to a
   log, the journal, git or a Claude chat).
5. **Narrow surface.** GET and HEAD only, a per-address rate limit, security headers, no
   indexing, requests to the bare IP or other names dropped, and fail2ban blocking an address
   for a day after five wrong passwords.
6. **Ports 80 and 443 open** in the EC2 security group (Raj, in the AWS console). Nothing else
   is opened; PostgreSQL, the engine and SSH rules are unchanged.

## Alternatives rejected

- **Tailscale**: no public port, but needs an app on each device; Raj prefers a plain link.
- **Cloudflare Tunnel and Access**: no open port, but needs a domain on Cloudflare and an
  account; heavier than this for one read-only page.
- **Exposing uvicorn directly, or without a login**: anyone who finds the address would see
  positions and P&L, and the app would face the internet without TLS or rate limits.

## Consequences

- The trading server now has a public HTTPS port. A breach of nginx or the dashboard could
  reach the host that holds the Kite token and the database. Accepted while trading is paper
  only; **review this before M6** adds a Kite order adapter (options then: Tailscale or
  Cloudflare Access, or the dashboard on another machine).
- The dashboard is reachable only while the server runs (08:30 to 17:00 IST on weekdays,
  longer on research days).
- Keep Ubuntu's security updates on (nginx, openssl). Rotate the password with
  `deploy/nginx/install.sh DOMAIN --new-password`.
