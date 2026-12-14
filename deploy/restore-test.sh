#!/usr/bin/env bash
# Restore drill (NFR-08): prove a dump can be restored, without touching the live database.
#
#   sudo ALGOT_HOST_DIR=/srv/algot deploy/restore-test.sh                 # newest local dump
#   sudo ALGOT_HOST_DIR=/srv/algot deploy/restore-test.sh --from-s3       # newest copy in S3
#   sudo ALGOT_HOST_DIR=/srv/algot deploy/restore-test.sh /path/x.dump    # a given dump
#
# It starts a throwaway PostgreSQL container (same image as the live one, no network, its own
# temporary volume, one CPU), applies the roles file if there is one, runs pg_restore with
# --exit-on-error, then compares the schema revision and row counts of key tables with the
# live database, prints how long it took, and removes the container, the volume and any
# downloaded file. The live database is only read (a few SELECT count(*)), never written.
#
# Needs about 14 GB free for a 14 GB database (ALGOT_RESTORE_MIN_FREE_GB, default 20) and
# refuses to run 09:00-15:45 IST on weekdays (ALGOT_RESTORE_FORCE=1 overrides; don't).
# Result: one line appended to $ALGOT_HOST_DIR/backups/restore-test.log and a Telegram
# message (deploy/notify.sh). Exit: 0 restored and checked, 1 failed, 64 bad usage.
set -euo pipefail
umask 077

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
host_dir="${ALGOT_HOST_DIR:-$here/../var}"
backups="$host_dir/backups"
notify="${ALGOT_NOTIFY:-$here/notify.sh}"
min_free="${ALGOT_RESTORE_MIN_FREE_GB:-20}"
now="${ALGOT_RESTORE_NOW:-$(date +%s)}"
name="algot-restore-test"
compose=(docker compose -f "$here/docker-compose.yml")

# ---- guards
dow="$(TZ=Asia/Kolkata date -d "@$now" +%u)"
hhmm="$((10#$(TZ=Asia/Kolkata date -d "@$now" +%H%M)))"
if [[ -z "${ALGOT_RESTORE_FORCE:-}" ]] && ((dow <= 5 && hhmm >= 900 && hhmm < 1545)); then
  echo "restore-test: refusing during market hours (09:00-15:45 IST, Mon-Fri); run it after the close" >&2
  exit 1
fi
free_gb="$(df -BG --output=avail "$host_dir" | tail -1 | tr -dc 0-9)"
if ((free_gb < min_free)); then
  echo "restore-test: only ${free_gb} GB free, need ${min_free}; not starting" >&2
  exit 1
fi

# ---- choose the dump
work=""
cleanup() {
  docker rm -f "$name" >/dev/null 2>&1 || true
  docker volume rm "$name" >/dev/null 2>&1 || true
  [[ -n "$work" ]] && rm -rf "$work"
}
trap cleanup EXIT

case "${1:-}" in
  --from-s3)
    uri="$(grep -E '^ALGOT_BACKUP_S3_URI=' "$host_dir/backup-offsite.env" 2>/dev/null | tail -1 | cut -d= -f2- | tr -d '"'"'")"
    [[ "$uri" =~ ^s3:// ]] || { echo "restore-test: no ALGOT_BACKUP_S3_URI in backup-offsite.env" >&2; exit 64; }
    uri="${uri%/}"
    work="$host_dir/restore-test"; mkdir -p "$work"
    image="${ALGOT_AWS_CLI_IMAGE:-amazon/aws-cli:2.43.7@sha256:7c55c4b0a46756763006bc78766dcbcbb30f1642f26a5ec73b31af255bff12bd}"
    aws() { docker run --rm --network host -e AWS_REGION="${ALGOT_AWS_REGION:-ap-south-1}" -v "$work:/w" "$image" "$@"; }
    latest="$(aws s3 ls "$uri/" | awk '{print $4}' | grep -E '^algot-.*\.dump$' | sort | tail -1)"
    [[ -n "$latest" ]] || { echo "restore-test: no dump under $uri" >&2; exit 1; }
    for f in "$latest" "$latest.sha256" "${latest%.dump}.roles.sql"; do
      aws s3 cp "$uri/$f" "/w/$f" --only-show-errors || [[ "$f" == *.roles.sql ]]
    done
    dump="$work/$latest"
    ;;
  -*) echo "usage: $0 [--from-s3 | DUMP]" >&2; exit 64 ;;
  "") dump="$(ls -1 "$backups"/algot-*.dump 2>/dev/null | sort | tail -1)" ;;
  *) dump="$1" ;;
esac
[[ -f "$dump" ]] || { echo "restore-test: no dump found" >&2; exit 1; }
dir="$(dirname "$dump")"; base="$(basename "$dump")"
if [[ -f "$dump.sha256" ]]; then
  (cd "$dir" && sha256sum --quiet -c "$base.sha256") || { echo "restore-test: checksum mismatch for $base" >&2; exit 1; }
else
  echo "restore-test: warning: no .sha256 next to $base" >&2
fi
roles="$dir/${base%.dump}.roles.sql"

fail() {
  echo "restore-test: FAILED: $1" >&2
  echo "$(date -u +%FT%TZ) FAILED $base: $1" >>"$backups/restore-test.log"
  "$notify" CRITICAL "Restore test FAILED for $base: $1" || true
  exit 1
}

# ---- throwaway server
image="$(docker inspect -f '{{.Config.Image}}' algot-postgres-1 2>/dev/null || true)"
[[ -n "$image" ]] || fail "cannot read the live postgres image (is algot-postgres-1 running?)"
started=$(date +%s)
docker run -d --name "$name" --network none --cpus 1 -v "$name:/var/lib/postgresql/data" \
  -e POSTGRES_USER=algot -e POSTGRES_PASSWORD=restore-test -e POSTGRES_DB=algot "$image" >/dev/null \
  || fail "could not start the scratch container"
for _ in $(seq 60); do
  docker exec "$name" pg_isready -U algot -q 2>/dev/null && break
  sleep 2
done
docker exec "$name" pg_isready -U algot -q || fail "scratch server did not start"
sleep 3  # the image restarts the server once after initdb

if [[ -f "$roles" ]]; then  # "role algot already exists" is expected and harmless
  docker exec -i "$name" psql -q -U algot -d postgres <"$roles" >/dev/null 2>&1 || true
fi
docker exec -i "$name" pg_restore -U algot -d algot --exit-on-error <"$dump" \
  || fail "pg_restore stopped with an error"

# ---- checks against the live database
q() { docker exec -i "$1" psql -U algot -d algot -tAc "$2" 2>/dev/null | tr -d '[:space:]'; }
live_rev="$(ALGOT_HOST_DIR="$host_dir" "${compose[@]}" exec -T postgres psql -U algot -d algot -tAc 'SELECT version_num FROM alembic_version' 2>/dev/null | tr -d '[:space:]')"
rest_rev="$(q "$name" 'SELECT version_num FROM alembic_version')"
[[ -n "$rest_rev" ]] || fail "restored database has no alembic_version"
report="revision $rest_rev (live $live_rev)"
for t in instruments candles_1m trading_calendar orders executions events commands; do
  n="$(q "$name" "SELECT count(*) FROM $t")"
  [[ "$n" =~ ^[0-9]+$ ]] || fail "table $t missing in the restore"
  report+=", $t $n"
done
(( $(q "$name" 'SELECT count(*) FROM candles_1m') > 0 )) || fail "candles_1m is empty in the restore"
secs=$(( $(date +%s) - started ))
echo "$(date -u +%FT%TZ) OK $base in ${secs}s: $report" >>"$backups/restore-test.log"
echo "restore-test ok: $base restored in ${secs}s; $report"
"$notify" INFO "Restore test OK: $base restored in $((secs / 60)) min; $report" || true
