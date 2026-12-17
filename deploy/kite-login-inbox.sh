#!/usr/bin/env bash
# Finish a Kite login handed over from Telegram (ADR-0026). Run by algot-kite-login.service
# when the engine writes $ALGOT_HOST_DIR/login-inbox/kite-request.txt after Raj sends
# `/login <address>` to the bot.
#
#   sudo ALGOT_HOST_DIR=/srv/algot deploy/kite-login-inbox.sh
#
# The engine has no API secret, so the exchange runs in the jobs container (which reads
# kite.env), exactly like `ktrade-login`: `kite login --request-file` reads the request, deletes
# it, swaps it for the day's token and writes kite/kite-token.env. That file change starts
# algot-preopen-kite.service as usual. The outcome goes to Telegram through deploy/notify.sh.
# A request older than ALGOT_LOGIN_MAX_AGE_S (600 s) is dropped: Kite's code lasts minutes.
# Exit 0 done or nothing to do; 1 the login failed (alerted).
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
host_dir="${ALGOT_HOST_DIR:-$here/../var}"
notify="${ALGOT_NOTIFY:-$here/notify.sh}"
docker_bin="${ALGOT_DOCKER:-docker}"
max_age="${ALGOT_LOGIN_MAX_AGE_S:-600}"
now="${ALGOT_LOGIN_NOW:-$(date +%s)}"   # epoch seconds; tests set it
inbox="$host_dir/login-inbox/kite-request.txt"

[[ -s "$inbox" ]] || exit 0
age=$((now - $(stat -c %Y "$inbox")))
if ((age > max_age)); then
  rm -f "$inbox"
  "$notify" WARNING "Kite login request from Telegram was $((age / 60)) min old and was dropped. Send /login for a new link." || true
  exit 0
fi

out="$(ALGOT_HOST_DIR="$host_dir" "$docker_bin" compose -f "$here/docker-compose.yml" run --rm -T jobs \
  kite login --env paper --request-file /app/var/login-inbox/kite-request.txt \
  --token-file /app/var/kite/kite-token.env 2>&1)"
rc=$?
rm -f "$inbox"   # never reuse a request, whatever happened
if ((rc == 0)); then
  "$notify" INFO "Kite login OK at $(TZ=Asia/Kolkata date -d "@$now" +%H:%M) IST. Token valid until 06:00 tomorrow; pre-open Kite data loads now." || true
  exit 0
fi
reason="$(printf '%s\n' "$out" | grep -E '^(Kite error|config error):' | tail -1)"
"$notify" CRITICAL "Kite login from Telegram failed (exit $rc): ${reason:-see journalctl -u algot-kite-login}. Send /login for a new link and log in again, or run Kite-Login.cmd." || true
exit 1
