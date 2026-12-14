#!/usr/bin/env bash
# Send one Telegram message from the host (not from the engine), for things the engine cannot
# report itself: the engine is down, a systemd unit failed, no Kite login, low disk, backups.
#
#   deploy/notify.sh SEVERITY MESSAGE...       SEVERITY: INFO, WARNING or CRITICAL
#
# Reads ALGOT_TELEGRAM_BOT_TOKEN and ALGOT_TELEGRAM_CHAT_ID from $ALGOT_HOST_DIR/telegram.env
# (root-only 0600, never in git; docs/alerts.md). The file is parsed, not sourced. The token
# goes to curl on stdin (-K -), so it never appears in the process list or the journal.
# The message is always written to the journal too (logger -t algot-notify), so nothing is
# lost when Telegram is not configured or unreachable.
#
# Exit: 0 sent, 1 Telegram refused or unreachable, 3 Telegram not configured, 64 bad usage.
set -uo pipefail
umask 077

(($# >= 2)) || { echo "usage: $0 INFO|WARNING|CRITICAL MESSAGE..." >&2; exit 64; }
severity="$1"; shift
case "$severity" in INFO | WARNING | CRITICAL) ;; *) echo "bad severity $severity" >&2; exit 64 ;; esac
message="$*"
env_file="${ALGOT_TELEGRAM_ENV:-${ALGOT_HOST_DIR:-/srv/algot}/telegram.env}"

logger -t algot-notify -- "$severity: $message" 2>/dev/null || true

read_var() {  # read_var NAME: the value of NAME=... in the env file, quotes stripped
  local line
  line="$(grep -E "^$1=" "$env_file" 2>/dev/null | tail -1)" || return 0
  line="${line#*=}"
  line="${line%\"}"; line="${line#\"}"; line="${line%\'}"; line="${line#\'}"
  printf '%s' "$line"
}
token="$(read_var ALGOT_TELEGRAM_BOT_TOKEN)"
chat="$(read_var ALGOT_TELEGRAM_CHAT_ID)"
if [[ -z "$token" || -z "$chat" ]]; then
  echo "notify: Telegram not configured ($env_file); message only in the journal" >&2
  exit 3
fi

case "$severity" in CRITICAL) mark="!!!" ;; WARNING) mark="!" ;; *) mark="i" ;; esac
text="[$mark $severity] AlgoT host $(hostname -s): $message"
if printf 'url = "%s/bot%s/sendMessage"\n' "${ALGOT_TELEGRAM_API:-https://api.telegram.org}" "$token" |
  curl -sS --fail --max-time 15 --retry 3 --retry-delay 5 -K - -o /dev/null \
    --data-urlencode "chat_id=$chat" --data-urlencode "text=${text:0:4000}" 2>/dev/null; then
  exit 0
fi
echo "notify: Telegram did not accept the message (see the journal for the text)" >&2
exit 1
