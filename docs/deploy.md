# Deployment and daily operations (paper engine on the VPS)

State as of 14 Dec 2026 (server facts as verified 13 Dec; the cherry-pick below is as reported on 14 Dec, not re-verified), verified on the server by the operator's session. The repository is
public: connection details (address, SSH key, AWS account and resource ids, emails) are
deliberately not here. Ask Raj or read the AWS console.

## What runs where

- One Ubuntu 24.04 VPS (AWS EC2, Mumbai `ap-south-1`, 2 vCPU, 8 GB RAM, 60 GB disk (grown from 30 GB, 13 Dec 2026), an
  Elastic IP so the address survives stops). ADR-0010 describes the target (Tailscale, no public
  ports); that is not set up yet (M5). Exception: the read-only dashboard is served on 443
  through nginx with Let's Encrypt and a login (ADR-0027, docs/dashboard.md).
- **Schedule:** EventBridge Scheduler starts the instance at 08:30 IST and stops it at 17:00 IST,
  Monday to Friday. The first scheduled start was due on Mon 14 Dec 2026 and had not been
  observed when this was written (auto start 08:30, auto stop 17:00). Docker containers restart by themselves after a boot (tested).
- Docker Compose (`deploy/docker-compose.yml`): `postgres` and `engine` (`algot engine --env
  paper`) run all the time; `engine-migrate` and `jobs` are one-off. The checkout is
  `~/k-trade` on the server. Host folder `ALGOT_HOST_DIR=/srv/algot` holds `kite.env` (API key
  and secret, root-only 0600), `kite-api-key.env` (key only, for the engine), `kite/` (the day's
  token file, owned by uid 10001) and `data/`.
- systemd (`deploy/systemd/install.sh`): `algot-preopen-nse.timer` runs `deploy/preopen.sh
  --nse` at 08:35 IST; `algot-preopen-kite.path` runs `preopen.sh --kite` when the token file
  changes. Both are installed and active. `algot-backup-db.timer` (new, added by `install.sh`)
  runs `deploy/backup-db.sh` at 16:00 IST (see "Backups"); on success it starts
  `algot-backup-offsite.service` (copy to S3, [backups.md](backups.md)). `algot-watchdog.timer`
  checks the engine, the Kite login, disk and backups every 5 minutes in market hours, and every
  unit alerts by Telegram when it fails (`algot-notify@.service`, [alerts.md](alerts.md)).
  These three are added by this version's `install.sh` and are not on the server until it is
  deployed.
- Convenience wrappers `ktrade-jobs`, `ktrade-login`, `ktrade-keys` in `/usr/local/bin` on the
  server and scripts in `~/backfill` are **not in the repository**. `ktrade-jobs` is
  `sudo ALGOT_HOST_DIR=/srv/algot docker compose run --rm jobs "$@"`, `ktrade-login` is `jobs kite login --env paper
  --token-file /app/var/kite/kite-token.env`, `ktrade-keys` writes `kite.env` from a silent prompt.

## A trading day (IST)

| Time | What | Who |
|---|---|---|
| 08:30 | Instance starts | EventBridge |
| 08:35 | NSE files load: calendar, ban list, price bands (last 5 sessions), ASM/GSM from the NSE archive, F&O membership of the previous session (about 4 min) | systemd timer |
| 08:35 to 08:45 | **Kite login**, once a day, manual (ADR-0012, ADR-0020, ADR-0026): on the phone from the bot's 08:40 link, sending the address back with `/login <address>` ([alerts.md](alerts.md)), or by `Kite-Login.cmd` on Raj's PC (not in the repository). Not before about 08:35 (the instrument list may be stale). The token is accepted only if written after 06:00 IST. The token file change triggers instruments-sync and the previous session's candle backfill (about 2 min) | Raj |
| 09:00 | Engine builds the universe from the database and fails closed | engine |
| 09:15 | Live tick feed starts | engine |
| 15:10 / 15:15 / 15:20 | Flatten starts / alert if still open / no more orders | engine |
| 17:00 | Instance stops | EventBridge |
| any time | `/stopserver` on the AlgoT bot, `/startserver` on the power bot (ADR-0028, [alerts.md](alerts.md)) | Raj |

Log in by 08:45. After a late login the engine waits for the Kite part to load the previous
session's candles before it builds the universe (docs/oms.md point 18b), but the morning's bars
are still missing. Failed pre-open steps show only in the
journal (`journalctl -u algot-preopen-nse`) and, once `telegram.env` is set and this version is
installed, by Telegram (OnFailure); `compliance-coverage` exits 1 while evidence is missing.
The watchdog sends CRITICAL "No Kite login today" at 08:50 and a "Ready" message when all is
fine; no "Ready" by about 08:55 means the server did not start ([alerts.md](alerts.md)).

## Deploying a new version

```bash
cd ~/k-trade && git pull --ff-only
# kite.env and kite-api-key.env are root-only (0600) and compose reads them: use sudo with every compose command.
# If the new version has a migration, check that today's backup exists (ls /srv/algot/backups) or run deploy/backup-db.sh first.
sudo ALGOT_HOST_DIR=/srv/algot docker compose -f deploy/docker-compose.yml build engine engine-migrate jobs
sudo ALGOT_HOST_DIR=/srv/algot docker compose -f deploy/docker-compose.yml run --rm engine-migrate
sudo ALGOT_HOST_DIR=/srv/algot docker compose -f deploy/docker-compose.yml up -d engine
sudo deploy/systemd/install.sh            # re-installs the units
```

Do not deploy during market hours. The server is on 34433d7 with e96a953 (the PR 50 engine fix) cherry-picked on top, so its checkout is not a clean `main` commit: before `git pull --ff-only`, run `git status` and `git log --oneline -5`, and expect to reconcile the cherry-pick (for example `git reset --hard origin/main` after confirming nothing else is local). `main` (3e6aabc) adds exit safety (PR 44) and the dashboard (PRs 42, 45, 46, migration 0006); these are reviewed after the 14 Dec close and installed only after Mona says so. The database is at migration 0005 until then (the new migration needs the backup check above). The dashboard is opt-in (`--profile dashboard`, see dashboard.md) and needs its DB login created first.

## Backups and logs

- **Daily dump:** `deploy/backup-db.sh` runs from `algot-backup-db.timer` at 16:00 IST, Monday to Friday (after the
  close, before the 17:00 stop; `Persistent=true` catches up after a boot). It runs `pg_dump
  --format=custom` inside the postgres container to `/srv/algot/backups/algot-<UTC time>.dump`
  (0600, with a `.sha256`). It writes a `.partial` file, checks it with `pg_restore --list` and
  only then renames it. The newest 3 dumps are kept (`ALGOT_BACKUP_KEEP`); rotation runs only
  after a good dump, so a failing backup never deletes old ones. `pg_dump` runs under `nice 19 ionice -c3` inside the container, and it refuses to start with under 3 GB free (`ALGOT_BACKUP_MIN_FREE_GB`), deleting nothing. It
  does not block writers and is independent of the engine, so a failure cannot stop trading; it
  only fails its own unit: `journalctl -u algot-backup-db`. Same for paper and live.
- Measured 13 Dec 2026: database 14 GB, one full dump 878 MB, disk 60 GB with about 36 GB free. A **restore test needs about 14 GB** and now fits on this disk; run it once into a scratch database and drop that database afterwards. It has still not been done.
- Dumps are on the same disk (60 GB) as the database. `deploy/backup-offsite.sh` copies each
  new dump to S3 in Mumbai with an instance role that cannot delete (ADR-0025); it needs the
  one-time AWS setup and `/srv/algot/backup-offsite.env` in [backups.md](backups.md). Until then
  it exits 3 and does nothing. Each dump now also writes `algot-<time>.roles.sql` (roles, no
  passwords) for a restore on a fresh server.
- **Restore drill:** `sudo ALGOT_HOST_DIR=/srv/algot deploy/restore-test.sh [--from-s3]`
  restores into a throwaway container (never the live database), checks the revision and row
  counts and cleans up; after the close only. Full recovery steps: [backups.md](backups.md).
- **Container logs:** `postgres` and `engine` use Docker's json-file driver with `max-size 50m`
  and `max-file 3` (about 150 MB each at most). Recreating the containers (`up -d`) applies it and **drops the old container's log**: before the first `up -d` after this change run `sudo docker logs algot-engine-1 > /srv/algot/engine-before-rotation.log 2>&1` (same for `algot-postgres-1`).
  The engine's own audit trail is the database, which the dump covers. Engine logs are also written to `/srv/algot/logs`.

## Server state (14 Dec 2026)

- Engine fix of PR 50 (e96a953: one evaluation per closed minute, see HANDOVER.md "14 Dec 2026 incident") is cherry-picked onto 34433d7 and the engine was restarted at 1:20 PM IST on 14 Dec. This is as reported; verify with `git log` and `docker compose ps` on the server.
- `main` at 34433d7 is deployed, with tick recording on, `algot-backup-db.timer` active and engine
  logs in `/srv/algot/logs`.
- Exit safety (PR 44, which also carries the exit-pricing change of PRs 38 and 40), the dashboard and migration 0006 are merged to `main` but **not installed**. Review them after the 14 Dec close and ask Mona before installing. Deploy only after a market close.
- Daily check after the close: the day-end (SESSION_END) record of instruments evaluated per minute should be about the whole universe; a `THIN_MINUTE` warning means a minute had under 90% of the stocks.

## Limits to know

- NSE: `www.nseindia.com` refuses the VPS (HTTP 403). Do not work around it; the archive host
  `nsearchives.nseindia.com` works and is what the code uses. NSE also refuses after roughly 490
  fast bhavcopy downloads, so load history month by month with pauses.
- Backups: see "Backups" below. A restore has never been tested on the server; do the drill once.
- Tick recording (`paper.record_ticks`) is **on** from the deploy of PR 35 (oms.md point 6;
  Zerodha's data-storage confirmation was not obtained). Deploy only after a market close. The engine mounts
  `$ALGOT_HOST_DIR/data` read-write at `/app/var/data`, so files land in
  `$ALGOT_HOST_DIR/data/ticks/` on the host disk (the folder must belong to uid 10001, see
  marketdata.md).

## Disk use of tick recording

The server has about 36 GB free as of 13 Dec 2026 (shared with PostgreSQL, Docker images and logs). Rough
estimate for about 180 instruments at about one full-mode tick per second per instrument
over 09:15 to 15:30: about 4 million frames of about 184 bytes, so **roughly 0.7 to 1.2 GB per
day as NDJSON** (base64 inflates it by a third) and **about 0.2 to 0.4 GB gzipped**. This is a
calculation, not a measurement: check the first day's file size and update this section.

- Each engine start writes its own part file (`YYYYMMDD-paper.partN.ndjson`), so a restart
  never joins a half-written line or overwrites an earlier part. Closed files are gzipped in a
  worker thread after the day is complete and at the next start-up (about 40 s per GB; never
  while trading, and never replacing an existing `.gz`). Replay reads `.gz` and ignores one
  half-written last line.
- `paper.record_min_free_gb` (default 2): at start-up the recorder is not started below this
  free space; during the session free space is checked about every 1000 writes. When it
  falls under the limit, or a write fails, recording stops, a CRITICAL alert
  (`tick_recording_stopped`) is raised and trading continues. Recording never stops trading.
- Nothing deletes old files. Monitor with `df -h /srv/algot` and `du -sh /srv/algot/data/ticks`
  each week; copy old `.gz` files off the server (or delete them) before the disk fills.
- Kite's login is manual by design; automating it means storing the password and 2FA. From the phone it goes through Telegram (ADR-0026); the API secret stays in the jobs container.
