#!/usr/bin/env bash
# Install the pre-open timer, token watcher, Telegram login and server-stop watchers, daily backup timer, off-server copy, host watchdog
# and failure alerts (run as root on the server):
#   sudo deploy/systemd/install.sh [REPO_DIR] [ALGOT_HOST_DIR]
# Defaults: the checkout this script is in, and /srv/algot.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="${1:-$(cd "$here/../.." && pwd)}"
host_dir="${2:-/srv/algot}"
dest="${SYSTEMD_DIR:-/etc/systemd/system}"

[[ -x "$repo/deploy/preopen.sh" ]] || { echo "no deploy/preopen.sh in $repo" >&2; exit 1; }
for s in backup-db.sh backup-offsite.sh notify.sh watchdog.sh kite-login-inbox.sh \
         server-stop-inbox.sh; do
  [[ -x "$repo/deploy/$s" ]] || { echo "no deploy/$s in $repo" >&2; exit 1; }
done
[[ -d "$host_dir/kite" ]] || { echo "no kite/ folder in $host_dir (see docs/marketdata.md)" >&2; exit 1; }
# Telegram /login drop folder (ADR-0026): written by the engine and read by the jobs container,
# both uid 10001; nobody else may read it.
if [[ -z "${SYSTEMD_DIR:-}" ]]; then
  install -d -m 0700 -o 10001 -g 10001 "$host_dir/login-inbox"
fi

for unit in algot-preopen-nse.service algot-preopen-nse.timer \
            algot-preopen-kite.service algot-preopen-kite.path \
            algot-kite-login.service algot-kite-login.path \
            algot-server-stop.service algot-server-stop.path \
            algot-backup-db.service algot-backup-db.timer algot-backup-offsite.service \
            algot-notify@.service algot-watchdog.service algot-watchdog.timer; do
  sed -e "s#@REPO@#$repo#g" -e "s#@HOST_DIR@#$host_dir#g" "$here/$unit" >"$dest/$unit"
  chmod 0644 "$dest/$unit"
done

if [[ -z "${SYSTEMD_DIR:-}" ]]; then
  systemctl daemon-reload
  systemctl enable --now algot-preopen-nse.timer algot-preopen-kite.path algot-kite-login.path \
    algot-server-stop.path algot-backup-db.timer \
    algot-watchdog.timer
  systemctl list-timers algot-preopen-nse.timer --no-pager
fi
echo "installed: repo $repo, host dir $host_dir"
