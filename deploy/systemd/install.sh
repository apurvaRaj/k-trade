#!/usr/bin/env bash
# Install the pre-open timer, token watcher and daily backup timer (run as root on the server):
#   sudo deploy/systemd/install.sh [REPO_DIR] [ALGOT_HOST_DIR]
# Defaults: the checkout this script is in, and /srv/algot.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="${1:-$(cd "$here/../.." && pwd)}"
host_dir="${2:-/srv/algot}"
dest="${SYSTEMD_DIR:-/etc/systemd/system}"

[[ -x "$repo/deploy/preopen.sh" ]] || { echo "no deploy/preopen.sh in $repo" >&2; exit 1; }
[[ -x "$repo/deploy/backup-db.sh" ]] || { echo "no deploy/backup-db.sh in $repo" >&2; exit 1; }
[[ -d "$host_dir/kite" ]] || { echo "no kite/ folder in $host_dir (see docs/marketdata.md)" >&2; exit 1; }

for unit in algot-preopen-nse.service algot-preopen-nse.timer \
            algot-preopen-kite.service algot-preopen-kite.path \
            algot-backup-db.service algot-backup-db.timer; do
  sed -e "s#@REPO@#$repo#g" -e "s#@HOST_DIR@#$host_dir#g" "$here/$unit" >"$dest/$unit"
  chmod 0644 "$dest/$unit"
done

if [[ -z "${SYSTEMD_DIR:-}" ]]; then
  systemctl daemon-reload
  systemctl enable --now algot-preopen-nse.timer algot-preopen-kite.path algot-backup-db.timer
  systemctl list-timers algot-preopen-nse.timer --no-pager
fi
echo "installed: repo $repo, host dir $host_dir"
