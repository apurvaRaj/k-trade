# ADR-026: Daily Kite login from the phone through Telegram

- Status: Accepted for review (17 Dec 2026)
- Amends: ADR-0020 (the pasted address can also arrive by Telegram), ADR-0025 (adds `/login`
  to the phone commands)
- Keeps: ADR-0012 (the login stays manual; no password or TOTP is stored)
- Source: Raj, 17 Dec 2026: "just go ahead with the telegram zerodha login for now", after
  the server-operations plan of 16 Dec (option A, phone login via Telegram)

## Context

The daily Kite login needs `Kite-Login.cmd` on Raj's PC between 08:35 and 08:45 IST. Away
from the PC there is no way to log in, and the engine trades nothing without the token.
Zerodha's staff say the exchange requires a manual login at least once a day and advise
against automating it (Kite Connect forum, 2021 and later). Raj decided on 13 Dec 2026 that
the login stays manual.

## Decision

1. **Prompt.** On a trading day with no token yet, the host watchdog's first run from 08:35
   IST (08:40 in practice) sends one Telegram message with the Kite login link. `/login` sent
   to the bot returns the same link at any time.
2. **Manual login.** Raj opens the link on his phone and logs in on Zerodha's own page with his
   password and TOTP. Nothing of that is stored or seen by AlgoT.
3. **Hand-over.** Raj sends the bot the address he lands on, as `/login <address>` or on its
   own. The engine's Telegram poller (Raj's chat only, messages under 2 minutes old) checks it
   holds a `request_token` and writes only that token, owner-only, to
   `alerts.kite_login_inbox` (`/srv/algot/login-inbox/kite-request.txt` on the host). The
   engine holds no API secret and does not call Kite for this.
4. **Exchange.** `algot-kite-login.path` starts `deploy/kite-login-inbox.sh`, which runs
   `algot kite login --request-file ... --token-file ...` in the jobs container, the one that
   reads `kite.env` with the secret, as `ktrade-login` does. The command deletes the request
   file before the exchange, the script deletes it again afterwards, and a request older than
   10 minutes is dropped unused. The new token file starts the existing pre-open Kite steps.
5. **Report.** The script sends "Kite login OK" or the failure reason by Telegram
   (`deploy/notify.sh`). The 08:50 "No Kite login" alert stays and now mentions `/login`.

`Kite-Login.cmd` and `ktrade-login` keep working unchanged as the fallback.

## Why this is acceptable

- The request token in the Telegram chat is single-use, lasts a few minutes and is useless
  without the API secret, which stays in `kite.env` on the server. The access token never
  leaves the server and is never logged or sent.
- `/login` raises no risk limit and cannot place, resume or unblock anything, so it fits the
  ADR-0025 rule that phone commands only reduce risk or are neutral.
- Paper and live use the same flow (rule 11): it only produces the token file both read.

## Alternatives rejected

- **Automated login with the stored password and TOTP seed.** No daily effort, but it goes
  against the exchange's manual-login requirement as Zerodha states it, and anyone with the
  server would hold the full Zerodha login with 2FA defeated. Reverses Raj's 13 Dec decision.
- **A public callback page as the Kite redirect address.** One tap instead of a paste, but it
  needs a public port, TLS and a domain on the server that holds the token. Can be revisited
  with the dashboard's internet access.
- **Exchanging the token inside the engine.** Simpler, but puts the API secret in the
  long-running process that reads Telegram; the secret stays with the one-off jobs container.

## Consequences

- New host folder `/srv/algot/login-inbox` (uid 10001, 0700, created by `install.sh`), mounted
  into the engine and jobs containers; new units `algot-kite-login.path` and `.service`.
- The engine container needs `ALGOT_KITE_API_KEY` for the `/login` link; it already has it.
- Deploy: after a close, rebuild the images, recreate the engine and run `install.sh`.
