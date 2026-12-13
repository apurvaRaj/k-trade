# Deployment and daily operations (paper engine on the VPS)

State as of 13 Dec 2026, verified on the server by the operator's session. The repository is
public: connection details (address, SSH key, AWS account and resource ids, emails) are
deliberately not here. Ask Raj or read the AWS console.

## What runs where

- One Ubuntu 24.04 VPS (AWS EC2, Mumbai `ap-south-1`, 2 vCPU, 8 GB RAM, 30 GB disk, an
  Elastic IP so the address survives stops). ADR-0010 describes the target (Tailscale, no public
  ports); that is not set up yet (M5).
- **Schedule:** EventBridge Scheduler starts the instance at 08:30 IST and stops it at 17:00 IST,
  Monday to Friday. The first scheduled start was due on Mon 14 Dec 2026 and had not been
  observed when this was written. Docker containers restart by themselves after a boot (tested).
- Docker Compose (`deploy/docker-compose.yml`): `postgres` and `engine` (`algot engine --env
  paper`) run all the time; `engine-migrate` and `jobs` are one-off. The checkout is
  `~/k-trade` on the server. Host folder `ALGOT_HOST_DIR=/srv/algot` holds `kite.env` (API key
  and secret, root-only 0600), `kite-api-key.env` (key only, for the engine), `kite/` (the day's
  token file, owned by uid 10001) and `data/`.
- systemd (`deploy/systemd/install.sh`): `algot-preopen-nse.timer` runs `deploy/preopen.sh
  --nse` at 08:35 IST; `algot-preopen-kite.path` runs `preopen.sh --kite` when the token file
  changes. Both are installed and active. `algot-backup-db.timer` (new, added by `install.sh`)
  runs `deploy/backup-db.sh` at 16:00 IST (see "Backups").
- Convenience wrappers `ktrade-jobs`, `ktrade-login`, `ktrade-keys` in `/usr/local/bin` on the
  server and scripts in `~/backfill` are **not in the repository**. `ktrade-jobs` is
  `sudo ALGOT_HOST_DIR=/srv/algot docker compose run --rm jobs "$@"`, `ktrade-login` is `jobs kite login --env paper
  --token-file /app/var/kite/kite-token.env`, `ktrade-keys` writes `kite.env` from a silent prompt.

## A trading day (IST)

| Time | What | Who |
|---|---|---|
| 08:30 | Instance starts | EventBridge |
| 08:35 | NSE files load: calendar, ban list, price bands (last 5 sessions), ASM/GSM from the NSE archive, F&O membership of the previous session (about 4 min) | systemd timer |
| 08:35 to 08:45 | **Kite login**, once a day, manual (ADR-0012, ADR-0020). The token file change triggers instruments-sync and the previous session's candle backfill (about 2 min) | Raj |
| 09:00 | Engine builds the universe from the database and fails closed | engine |
| 09:15 | Live tick feed starts | engine |
| 15:10 / 15:15 / 15:20 | Flatten starts / alert if still open / no more orders | engine |
| 17:00 | Instance stops | EventBridge |

Log in by 08:45. A login after 09:00 can build the universe before the Kite part has loaded the
previous session's candles (docs/oms.md point 18b). Failed pre-open steps show only in the
journal (`journalctl -u algot-preopen-nse`); `compliance-coverage` exits 1 while evidence is missing.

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

Do not deploy during market hours. The server was on commit 540df76 (PR #31); `main` was 1c22ddd
(PRs #30 and #32 not yet deployed, planned after Monday's close). The database is at migration 0005.

## Backups and logs

- **Daily dump:** `deploy/backup-db.sh` runs from `algot-backup-db.timer` at 16:00 IST, Monday to Friday (after the
  close, before the 17:00 stop; `Persistent=true` catches up after a boot). It runs `pg_dump
  --format=custom` inside the postgres container to `/srv/algot/backups/algot-<UTC time>.dump`
  (0600, with a `.sha256`). It writes a `.partial` file, checks it with `pg_restore --list` and
  only then renames it. The newest 3 dumps are kept (`ALGOT_BACKUP_KEEP`); rotation runs only
  after a good dump, so a failing backup never deletes old ones. `pg_dump` runs under `nice 19 ionice -c3` inside the container, and it refuses to start with under 3 GB free (`ALGOT_BACKUP_MIN_FREE_GB`), deleting nothing. It
  does not block writers and is independent of the engine, so a failure cannot stop trading; it
  only fails its own unit: `journalctl -u algot-backup-db`. Same for paper and live.
- Measured 13 Dec 2026: database 14 GB, one dump 878 MB, disk 29 GB with 8 GB free. A **restore test needs about 14 GB** and cannot run on this disk; do it on another machine or a bigger volume.
- Dumps are on the same disk (30 GB) as the database. Copy them off the instance (S3 or similar)
  before relying on them; that is not set up yet and needs Raj's choice of bucket.
- **Restore** (to a scratch database first): `sudo docker compose -f deploy/docker-compose.yml
  exec -T postgres sh -c 'createdb -U algot restore_test && pg_restore -U algot -d restore_test'
  < /srv/algot/backups/algot-<time>.dump`.
- **Container logs:** `postgres` and `engine` use Docker's json-file driver with `max-size 50m`
  and `max-file 3` (about 150 MB each at most). Recreating the containers (`up -d`) applies it and **drops the old container's log**: before the first `up -d` after this change run `sudo docker logs algot-engine-1 > /srv/algot/engine-before-rotation.log 2>&1` (same for `algot-postgres-1`).
  The engine's own audit trail is the database, which the dump covers.

## Limits to know

- NSE: `www.nseindia.com` refuses the VPS (HTTP 403). Do not work around it; the archive host
  `nsearchives.nseindia.com` works and is what the code uses. NSE also refuses after roughly 490
  fast bhavcopy downloads, so load history month by month with pauses.
- Backups: see "Backups" below. A restore has never been tested on the server; do the drill once.
- The engine container mounts only `kite/`; with `paper.record_ticks: true` ticks would be
  written inside the container. It is false (Zerodha has not confirmed data storage).
- Kite's login is manual by design; automating it means storing the password and 2FA.
