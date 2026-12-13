#!/usr/bin/env bash
# Daily PostgreSQL dump with rotation (same for paper and live; the database is the audit trail).
#
#   ALGOT_HOST_DIR=/srv/algot deploy/backup-db.sh
#
# Writes $ALGOT_HOST_DIR/backups/algot-<UTC timestamp>.dump (pg_dump custom format, already
# compressed) plus a .sha256 next to it, 0600. The dump is written to a .partial file, checked
# with pg_restore --list and only then renamed, so a failed run never leaves something that
# looks like a backup. Only the newest ALGOT_BACKUP_KEEP (default 14) verified dumps are kept;
# rotation runs only after a successful dump, so a failing backup never deletes old ones.
#
# Safe next to a running engine: pg_dump takes a snapshot and does not block writers, it runs at
# idle CPU and I/O priority under systemd, and nothing in the engine depends on it.
# Exit: 0 done, 1 failed (see journal: journalctl -u algot-backup-db), 75 another run is active.
set -euo pipefail
umask 077

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
host_dir="${ALGOT_HOST_DIR:-$here/../var}"
dest="$host_dir/backups"
keep="${ALGOT_BACKUP_KEEP:-14}"
compose=(docker compose -f "$here/docker-compose.yml")
[[ "$keep" =~ ^[0-9]+$ && "$keep" -ge 1 ]] || { echo "ALGOT_BACKUP_KEEP must be >= 1" >&2; exit 64; }

mkdir -p "$dest"
exec 9>"$dest/.lock"
flock -n 9 || { echo "another backup is running" >&2; exit 75; }

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
out="$dest/algot-$stamp.dump"
trap 'rm -f "$out.partial"' EXIT

ALGOT_HOST_DIR="$host_dir" "${compose[@]}" exec -T postgres \
  pg_dump -U algot -d algot --format=custom >"$out.partial"

# Verify: non-empty and readable by pg_restore (catalogue check, no restore).
[[ -s "$out.partial" ]] || { echo "dump is empty" >&2; exit 1; }
ALGOT_HOST_DIR="$host_dir" "${compose[@]}" exec -T postgres pg_restore --list <"$out.partial" >/dev/null

mv "$out.partial" "$out"
(cd "$dest" && sha256sum "$(basename "$out")" >"$(basename "$out").sha256")
echo "backup ok: $out ($(stat -c %s "$out") bytes)"

# Rotation: drop everything but the newest $keep dumps (timestamps sort lexically).
mapfile -t old < <(ls -1 "$dest"/algot-*.dump 2>/dev/null | sort -r | tail -n +"$((keep + 1))")
for f in "${old[@]}"; do
  rm -f -- "$f" "$f.sha256"
  echo "rotated out: $f"
done
