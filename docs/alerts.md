# Alerts and phone commands (Telegram)

What tells Raj that something is wrong, and how he stops the bot from his phone. Two senders,
because the engine cannot report its own death:

| Sender | Runs in | Sends | Needs |
|---|---|---|---|
| Engine alert outbox (`alerts/sender.py`, FR-14) | the engine process | kill switch used, breakers, fills, login and feed problems, end of day, tick recording stopped, every other `event_with_alert` | engine running |
| Host scripts (`deploy/notify.sh`, `deploy/watchdog.sh`) | systemd on the server | engine down, restarted or hung; no Kite login by 08:50; low disk; no backup by 16:30; any failed pre-open, backup or off-server copy unit; the daily "Ready" message | Docker and the network |

Both read the same two values from `/srv/algot/telegram.env` (root-only, never in git):

```
ALGOT_TELEGRAM_BOT_TOKEN=...
ALGOT_TELEGRAM_CHAT_ID=...
```

`ALGOT_TELEGRAM_CHAT_ID` wins over `alerts.telegram_chat_id` in `config/base.yaml`, which stays
`null` because the repository is public. Without the file, the engine logs alerts and the host
scripts write them to the journal (`journalctl -t algot-notify`).

## What alerts when

| Situation | Message | From |
|---|---|---|
| Server did not start at 08:30 | **no "Ready" message by about 08:55** (the server cannot report its own absence; see "Dead-man's switch") | watchdog |
| All fine after 08:50 | INFO "Ready: engine running, Kite login 08:41, 31 GB free." once a day | watchdog |
| No Kite login by 08:50 IST on a trading day | CRITICAL, then INFO when the login arrives | watchdog |
| Engine container not running | CRITICAL, then INFO when it runs again | watchdog |
| Engine container restarted | WARNING (it resumes the day from the database) | watchdog |
| Engine log silent for 5 minutes (heartbeat is every minute) | CRITICAL: probably hung | watchdog |
| Pre-open NSE or Kite step failed (oms.md 18a) | CRITICAL "algot-preopen-... failed" | systemd OnFailure |
| Daily dump or off-server copy failed | CRITICAL "algot-backup-... failed" | systemd OnFailure |
| No dump from today by 16:30 | WARNING | watchdog |
| Free disk under 8 GB / under 3 GB | WARNING / CRITICAL | watchdog |
| Kill switch, flatten, breakers, reconciliation mismatch, tick recording stopped, ... | as the engine writes them | engine outbox |

Each watchdog check alerts once a day when it goes bad and once when it recovers. The watchdog
runs every 5 minutes, 08:40 to 16:55 IST, Monday to Friday, reads only and never restarts
anything. The Kite-login check skips NSE holidays (calendar read from the image once a day).

## Phone commands

Send these to the bot from Raj's own chat. Messages from any other chat are ignored and not
answered. A message older than 2 minutes is refused (so a `/kill` typed while the server was
off does not fire the next morning): send it again.

| Command | Effect (same as `algot ops ...`) |
|---|---|
| `/kill [reason]` | exit every position, cancel working entries, no entries today, **block the next session** (clear with `algot ops unblock` on the server) |
| `/flatten [reason]` | exit every position, pause entries |
| `/pause [reason]` | no new entries; positions keep their stops |
| `/status` | next-session block, today's kills, pauses and breakers, recent commands, last reconciliation, unsent alerts |

`resume` and `unblock` raise risk, so they stay on the server's CLI. The bot answers "queued"
and then the engine's result (DONE or REJECTED) within about 10 seconds.

**Order path note.** `engine/telegram_ops.py` only inserts a `commands` row with source
`telegram`, exactly like the CLI. The engine's `CommandProcessor` applies it with the same
session code in paper and live (rule 11); `/kill` and `/flatten` make the session exit
positions through the OMS. Nothing new talks to the broker. The bot runs inside the engine
process, so commands work only while the engine runs, which is also the only time there is
something to stop. If the engine is down, nothing is trading through it.

## Dead-man's switch (optional, for "server did not start")

The watchdog can only speak when the server is up. Two ways to notice a missed 08:30 start:

1. **Free, no setup:** expect the "Ready" message every trading morning. No message by 08:55
   means look at the AWS console.
2. **Automatic:** create a free check at a dead-man's-switch service (for example
   healthchecks.io: schedule `*/5 8-16 * * 1-5`, time zone Asia/Kolkata, grace 15 minutes,
   Telegram integration). Put its ping URL in `/srv/algot/watchdog.env` as
   `ALGOT_HEARTBEAT_URL=https://hc-ping.com/<uuid>` (root-only; it is not a password, but
   anyone with it can silence the check). Each clean watchdog run pings it; the service alerts
   when the pings stop. This is a third-party service: Raj's choice.

## Setup on the server (after the 15:30 close; Raj or his PC session)

1. **Create the bot** (phone, 2 minutes): in Telegram open `@BotFather`, send `/newbot`, pick a
   name and a username ending in `bot`. BotFather shows the token: keep it there, do not paste
   it in any chat with Claude. Send `/setjoingroups` -> your bot -> `Disable`.
2. **Find your chat id:** send any message (for example `hi`) to your new bot. On the server:
   ```bash
   read -rsp 'Bot token: ' T; echo
   curl -s "https://api.telegram.org/bot$T/getUpdates" | grep -o '"chat":{"id":[0-9-]*' | head -1
   ```
   The number after `"id":` is the chat id.
3. **Write the env file** (still in the same shell, so the token is not typed twice):
   ```bash
   read -rp 'Chat id: ' C
   sudo install -m 600 -o root -g root /dev/null /srv/algot/telegram.env
   printf 'ALGOT_TELEGRAM_BOT_TOKEN=%s\nALGOT_TELEGRAM_CHAT_ID=%s\n' "$T" "$C" | sudo tee /srv/algot/telegram.env >/dev/null
   unset T C
   ```
4. **Test the host path:** `sudo ALGOT_HOST_DIR=/srv/algot deploy/notify.sh INFO "test from the server"`.
   The message should arrive within seconds. Exit 3 means the file is not readable or empty.
5. **Deploy this version** per [deploy.md](deploy.md) ("Deploying a new version"): pull, build,
   `up -d engine` (the engine reads `telegram.env` only when the container is created), then
   `sudo deploy/systemd/install.sh` to add the watchdog, notify and off-server units.
6. **Test the engine path:** send `/status` to the bot; it should answer within a few seconds.
   Then `ktrade-jobs ops status --env paper` (the server's wrapper for
   `sudo ALGOT_HOST_DIR=/srv/algot docker compose -f deploy/docker-compose.yml run --rm jobs ...`)
   should show no unsent alerts.
7. **Test the watchdog:** `sudo systemctl start algot-watchdog.service; journalctl -u algot-watchdog -n 20`.
   After 08:50 on a trading day the first run sends "Ready".
8. **Rehearse the kill switch** only after the close or on a weekend, never while a position is
   open: `/kill rehearsal` answers DONE with `next_session_blocked`; then on the server
   `ktrade-jobs ops unblock --env paper --reason "rehearsal"`. Skipping the unblock leaves the next session blocked.

To rotate the token: `/revoke` in BotFather, then repeat step 3 and `up -d engine`.
