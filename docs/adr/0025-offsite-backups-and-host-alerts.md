# ADR-025: Off-server backups in S3 Mumbai, host watchdog alerts, Telegram commands that only reduce risk

- Status: Accepted for review (14 Dec 2026)
- Amends: ADR-0010 (single VPS; backups no longer only on its disk), ADR-0011 (Telegram
  commands limited to risk-reducing ones)
- Source: Raj's approval on 14 Dec 2026 of "Telegram alerts this week" and "copy backups off
  the server and test one restore"

## Context

On 14 Dec the paper engine ran its first day. Alerts went only to the engine log, the kill
switch needed SSH, and the daily dump sat on the same 60 GB disk as the database. A dead
engine, a missed 08:30 start or a missing Kite login would go unnoticed while Raj travels.
The engine's own alert outbox (FR-14) cannot report the engine's own failure.

## Decision

1. **Two alert senders, one Telegram bot.** The engine outbox stays as it is. A host watchdog
   (`deploy/watchdog.sh`, systemd timer every 5 minutes in market hours, read only) and
   systemd `OnFailure=` hooks send through `deploy/notify.sh` what the engine cannot: engine
   down, restarted or hung, no Kite login by 08:50 IST, low disk, no backup, failed pre-open
   or backup units, and one "Ready" message a day. The bot token and chat id live in one
   root-only file, `/srv/algot/telegram.env`; the chat id is not in the public repository.
2. **Missed instance start**: the absence of the "Ready" message, and optionally a
   third-party dead-man's switch pinged by the watchdog (Raj's choice). No AWS Lambda.
3. **Telegram commands** (ADR-0011): long polling inside the engine, Raj's chat id only,
   messages older than 2 minutes refused. Only `/kill`, `/flatten`, `/pause` and `/status`;
   `resume` and `unblock` stay on the server's CLI. A command is a `commands` row with source
   `telegram`, applied by the same `CommandProcessor` and session code as the CLI, in paper
   and live alike (rule 11). Nothing new calls the broker.
4. **Off-server copy**: after each verified dump, upload to an S3 bucket in ap-south-1 with a
   pinned AWS CLI container. Credentials come from an EC2 instance role restricted to one
   prefix; the bucket policy denies that role every delete and every retention change.
   Versioning on; lifecycle expires dumps after 30 days. Dumps now include the cluster roles
   (no passwords) so a fresh server can be restored.
5. **Restore drill**: `deploy/restore-test.sh` restores into a throwaway container (never the
   live database) and checks revision and row counts; run once now and monthly (NFR-08's
   weekly test needs WAL archiving, still M5).

## Alternatives rejected

- Lambda or CloudWatch alarms for every check (more AWS setup and a second copy of the bot
  token); kept as a later option for the missed-start case.
- Access keys on the server for S3 (long-lived secret on disk); instance role instead.
- Glacier or Standard-IA (minimum storage durations and retrieval fees outweigh savings at
  about 27 GB).
- All operator commands from the phone (a stolen or misread phone could resume trading after a
  breaker or kill).

## Consequences

About USD 0.7 a month for S3 (a running cost for gate A10). Raj must create the bot, the
bucket and the role (docs/alerts.md, docs/backups.md). The host scripts need Docker and the
network; they cannot report a server that is off, which is why the daily "Ready" message
matters. Point-in-time recovery (WAL) is still open.
