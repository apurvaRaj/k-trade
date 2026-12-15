#!/usr/bin/env bash
# Daily PostgreSQL dump with rotation (same for paper and live; the database is the audit trail).
#
#   ALGOT_HOST_DIR=/srv/algot deploy/backup-db.sh
#
# Writes $ALGOT_HOST_DIR/backups/algot-<UTC timestamp>.dump (pg_dump custom format, already
# compressed) plus a .sha256 next to it, 0600. The dump is written to a .partial file, checked
# with pg_restore --list and only then renamed, so a failed run never leaves something that
# looks like a backup. algot-<UTC timestamp>.roles.sql holds the database roles (no passwords). Only the newest ALGOT_BACKUP_KEEP (default 3) verified dumps are kept;
# rotation runs only after a successful dump, so a failing backup never deletes old ones.
#
# Safe next to a running engine: pg_dump takes a snapshot and does not block writers, pg_dump runs
# under nice 19 and idle I/O class inside the container, and nothing in the engine depends on it.
# Exit: 0 done, 1 failed (see journal: journalctl -u algot-backup-db), 75 another run is active.
set -euo pipefail
umask 077

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
host_dir="${ALGOT_HOST_DIR:-$here/../var}"
dest="$host_dir/backups"
keep="${ALGOT_BACKUP_KEEP:-3}"
min_free_gb="${ALGOT_BACKUP_MIN_FREE_GB:-3}"
compose=(docker compose -f "$here/docker-compose.yml")
[[ "$keep" =~ ^[0-9]+$ && "$keep" -ge 1 ]] || { echo "ALGOT_BACKUP_KEEP must be >= 1" >&2; exit 64; }

mkdir -p "$dest"
# Refuse to start when the disk is nearly full: the engine and database need the space more
# than a backup does. Nothing is written or deleted in that case.
free_gb="$(df -BG --output=avail "$dest" | tail -1 | tr -dc 0-9)"
if (( free_gb < min_free_gb )); then
  echo "only ${free_gb} GB free on $dest (need ${min_free_gb}); not starting" >&2
  exit 1
fi
exec 9>"$dest/.lock"
flock -n 9 || { echo "another backup is running" >&2; exit 75; }

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
out="$dest/algot-$stamp.dump"
trap 'rm -f "$out.partial"' EXIT

ALGOT_HOST_DIR="$host_dir" "${compose[@]}" exec -T postgres \
  nice -n 19 ionice -c3 pg_dump -U algot -d algot --format=custom >"$out.partial"

# Verify: non-empty and readable by pg_restore (catalogue check, no restore).
[[ -s "$out.partial" ]] || { echo "dump is empty" >&2; exit 1; }
ALGOT_HOST_DIR="$host_dir" "${compose[@]}" exec -T postgres pg_restore --list <"$out.partial" >/dev/null

mv "$out.partial" "$out"
(cd "$dest" && sha256sum "$(basename "$out")" >"$(basename "$out").sha256")
# Roles are cluster-wide, so pg_dump leaves them out; a restore on a new server needs them
# before the grants. No passwords are written (--no-role-passwords). Best effort: a failure
# here is reported but does not fail the backup.
roles="$dest/algot-$stamp.roles.sql"
if ALGOT_HOST_DIR="$host_dir" "${compose[@]}" exec -T postgres \
  pg_dumpall -U algot --roles-only --no-role-passwords >"$roles.partial" && [[ -s "$roles.partial" ]]; then
  mv "$roles.partial" "$roles"
else
  rm -f "$roles.partial"
  echo "warning: roles were not dumped" >&2
fi
echo "backup ok: $out ($(stat -c %s "$out") bytes)"

# Rotation: drop everything but the newest $keep dumps (timestamps sort lexically).
mapfile -t old < <(ls -1 "$dest"/algot-*.dump 2>/dev/null | sort -r | tail -n +"$((keep + 1))")
for f in "${old[@]}"; do
  rm -f -- "$f" "$f.sha256" "${f%.dump}.roles.sql" "$dest/.offsite/$(basename "$f").ok"
  echo "rotated out: $f"
done
