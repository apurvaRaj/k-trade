# ADR-028: Start and stop the EC2 server from Telegram

- Status: Accepted for review (17 Dec 2026)
- Amends: ADR-0025 (adds `/stopserver` to the phone commands; a second bot for `/startserver`)
- Keeps: the EventBridge schedule (start 08:30, stop 17:00 IST, Monday to Friday), ADR-0012
  (no AWS or broker keys on the server)
- Source: Raj, 17 Dec 2026: "CAN YOU CREATE TELEGRAM COMMANDS TO START AND STOP EC2
  INSTANCE ?", then "at least stop server can be simply implemented?"

## Context

The server runs only on the weekday schedule. Evening backtests and data loads need it on at
other times, and today that means signing in to the AWS console (which does not load in the
Claude app's browser) or editing the EventBridge stop. Raj wants both from his phone.

The engine's Telegram bot runs on the server, so it can stop the server but can never start
it. Starting needs something that runs while the server is off.

## Decision

### 1. `/stopserver [force]` on the existing AlgoT bot

1. **Engine** (`engine/telegram_ops.py`). Raj's chat only, message under 2 minutes old, like
   the other commands. Refused while any position is not CLOSED or FLAT, in any run; `force`
   does **not** override this (send `/flatten` first). Refused if the positions cannot be
   read. Without `force`, refused on a weekday between 09:00 and 15:40 IST. Otherwise the
   engine writes `normal|force <time>` to `alerts.server_stop_inbox`
   (`/srv/algot/login-inbox/server-stop.txt`, the folder ADR-0026 already mounts). The engine
   holds no AWS permission.
2. **Host** (`deploy/server-stop-inbox.sh`, started by `algot-server-stop.path`). Drops a
   request older than 5 minutes. Without `force`, checks the market-hours window again and
   refuses while a backup, off-server copy, pre-open or Kite login unit is active, or while a
   `jobs` container runs (a backtest or data load). Then sends "Stopping the server now" by
   Telegram, and calls EC2 `StopInstances` on its own instance id (from the metadata
   service) with the pinned AWS CLI image `backup-offsite.sh` already uses.
3. **Permission.** An inline policy on the existing instance role `algot-backup-writer`
   allows `ec2:StopInstances` on this one instance (`deploy/aws/self-stop-policy.json`).
   Nothing else. No keys on the server.

Never an OS `shutdown`: the instance's shutdown behaviour (stop or terminate) is not
verified, and the database and local backups live on its disk.

### 2. `/startserver` and `/server` on a second bot, through AWS Lambda

1. A Lambda function in ap-south-1 (`deploy/aws/power-bot/lambda_function.py`, Python 3.12,
   standard library and the runtime's boto3) behind a Lambda function URL, set as the
   webhook of a **new** Telegram bot. A new bot because the engine's bot reads updates with
   `getUpdates`, which Telegram refuses for a bot that has a webhook.
2. Checks: the `X-Telegram-Bot-Api-Secret-Token` header must equal the function's
   `WEBHOOK_SECRET` (else HTTP 403); the chat must be `ALLOWED_CHAT_ID` (else silence); the
   message must be under 2 minutes old (Telegram retries failed deliveries).
3. `/startserver` starts the instance only if it is `stopped`; `/server` reports the state;
   anything else, `/start` included, gets the list of commands. The reply goes back in the
   webhook response, so the function holds no bot token.
4. Permission: the function's role may `ec2:StartInstances` on this one instance and
   `ec2:DescribeInstances` (which has no resource-level permission)
   (`deploy/aws/power-bot/lambda-policy.json`). It **cannot stop** the server: only the
   engine knows whether a position is open. Reserved concurrency 1 caps what a flood of
   requests to the public URL can cost.

### Schedule

The EventBridge schedule stays. `/startserver` after 17:00 runs the server until
`/stopserver` (or the next 17:00 stop on a weekday); the 08:30 start of a running server does
nothing. A long run started before 17:00 is still cut at 17:00; moving that stop stays a
console change (or the idle-shutdown work in another thread).

## Why this is acceptable

- Starting and stopping the server places no order and raises no risk limit. A stop is
  refused while a position is open, and without `force` in market hours, during backups and
  during backtests, so it cannot cut a trading session or a dump halfway by accident.
- Paper and live use the same command and the same guards (rule 11).
- The public function URL does nothing without the secret header, and even then only for
  Raj's chat, and only starts one instance.

## Alternatives rejected

- **Lambda for both start and stop.** It cannot see positions, so the open-position guard
  would be lost; it would also need stop permission on a public URL.
- **OS shutdown from the server.** Shutdown behaviour unverified; terminate would lose the
  disk.
- **API Gateway in front of the Lambda.** Extra service for no gain at one user.
- **The same bot by webhook.** Would mean rewriting the engine's poller and making every
  phone command depend on AWS Lambda.

## Consequences

- One more bot and one Lambda for Raj to create (docs/alerts.md, "Start and stop the
  server"). Lambda and function URL cost: within the free tier at this use.
- A server started from the phone at a weekend or evening runs until stopped: Raj must send
  `/stopserver` when done. EC2 bills per second while it runs.
- `/stopserver` needs this version deployed (engine image, `install.sh`) and the inline
  policy; until then it answers "not set up" or the host reports the EC2 refusal.
