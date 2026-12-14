#!/usr/bin/env bash
# Copy the newest verified database dump off the server, to S3 in Mumbai (ADR-0025).
#
#   ALGOT_HOST_DIR=/srv/algot deploy/backup-offsite.sh
#
# Runs after a successful deploy/backup-db.sh (algot-backup-db.service OnSuccess=). Reads
# ALGOT_BACKUP_S3_URI (for example s3://algot-backups-xxxx/db) from
# $ALGOT_HOST_DIR/backup-offsite.env. There are **no AWS keys on the server**: the AWS CLI
# (pinned container image, host network so it reaches the instance metadata service) uses the
# EC2 instance role, which may put and read objects under that prefix but cannot delete them.
# Bucket versioning plus a lifecycle rule keep and expire copies (deploy/aws/, docs/backups.md).
#
# Steps: pick the newest dump that has a .sha256; check the checksum locally; upload the
# dump, its .sha256 and the roles file (if any); compare the uploaded size with the local
# size; write a marker so the same dump is not uploaded twice. Never deletes anything locally
# or in S3. Exit: 0 done or nothing new, 1 failed, 3 not configured, 75 another run is active.
set -euo pipefail
umask 077

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
host_dir="${ALGOT_HOST_DIR:-$here/../var}"
src="$host_dir/backups"
conf="$host_dir/backup-offsite.env"
image="${ALGOT_AWS_CLI_IMAGE:-amazon/aws-cli:2.43.7@sha256:7c55c4b0a46756763006bc78766dcbcbb30f1642f26a5ec73b31af255bff12bd}"
region="${ALGOT_AWS_REGION:-ap-south-1}"

uri="${ALGOT_BACKUP_S3_URI:-}"
if [[ -z "$uri" && -f "$conf" ]]; then
  uri="$(grep -E '^ALGOT_BACKUP_S3_URI=' "$conf" | tail -1 | cut -d= -f2- | tr -d '"'"'")"
fi
if [[ ! "$uri" =~ ^s3://[a-z0-9][a-z0-9.-]{1,61}[a-z0-9](/[A-Za-z0-9._/-]*)?$ ]]; then
  echo "backup-offsite: ALGOT_BACKUP_S3_URI not set or not an s3:// URI (see $conf)" >&2
  exit 3
fi
uri="${uri%/}"

mkdir -p "$src/.offsite"
exec 9>"$src/.offsite/.lock"
flock -n 9 || { echo "another off-server copy is running" >&2; exit 75; }

aws() {
  docker run --rm --network host -e AWS_REGION="$region" -v "$src:/b:ro" "$image" "$@"
}

newest="$(ls -1 "$src"/algot-*.dump 2>/dev/null | sort -r | while read -r f; do
  [[ -f "$f.sha256" ]] && { echo "$f"; break; }; done)"
[[ -n "$newest" ]] || { echo "backup-offsite: no verified dump in $src" >&2; exit 1; }
name="$(basename "$newest")"
if [[ -e "$src/.offsite/$name.ok" ]]; then
  echo "backup-offsite: $name already copied"
  exit 0
fi

(cd "$src" && sha256sum --quiet -c "$name.sha256") || { echo "backup-offsite: checksum mismatch for $name" >&2; exit 1; }

files=("$name" "$name.sha256")
roles="${name%.dump}.roles.sql"
[[ -f "$src/$roles" ]] && files+=("$roles")
for f in "${files[@]}"; do
  aws s3 cp "/b/$f" "$uri/$f" --only-show-errors --checksum-algorithm SHA256
done

# The object must exist with the same size as the local file.
bucket="${uri#s3://}"; bucket="${bucket%%/*}"
key="${uri#s3://$bucket}"; key="${key#/}"; key="${key:+$key/}$name"
remote_size="$(aws s3api head-object --bucket "$bucket" --key "$key" --query ContentLength --output text)"
local_size="$(stat -c %s "$newest")"
if [[ "$remote_size" != "$local_size" ]]; then
  echo "backup-offsite: size mismatch for $name (local $local_size, S3 $remote_size)" >&2
  exit 1
fi
date -u +%Y-%m-%dT%H:%M:%SZ >"$src/.offsite/$name.ok"
echo "backup-offsite ok: $uri/$name ($local_size bytes)"
