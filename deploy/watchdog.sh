#!/usr/bin/env bash
# Host watchdog: checks what the engine cannot report about itself and alerts by Telegram
# (deploy/notify.sh). Run by algot-watchdog.timer every 5 minutes, 08:40 to 16:55 IST, Mon-Fri.
#
#   ALGOT_HOST_DIR=/srv/algot deploy/watchdog.sh
#
# Checks (each alerts once a day when it goes bad and once when it is fine again):
#   engine-down     the engine container is not running                         CRITICAL
#   engine-restart  the engine container restarted since the last check         WARNING
#   engine-silent   no engine log line for ALGOT_WATCHDOG_SILENT_MIN (5) min      CRITICAL
#                   (the engine logs a heartbeat every minute; silence = hung)
#   kite-login      trading day, after ALGOT_WATCHDOG_LOGIN_DEADLINE (08:50 IST),
#                   and no token file written after 06:00 IST today              CRITICAL
# Before that deadline (from ALGOT_WATCHDOG_LOGIN_PROMPT, 08:35 IST; the first run is 08:40) and
# with no login yet, it sends one INFO message with the Kite login link for the phone
# (Telegram /login, ADR-0026). The link holds the API key (from kite-api-key.env), not a secret.
#   disk            free space under ALGOT_WATCHDOG_MIN_FREE_GB (8)              WARNING
#                   or under ALGOT_WATCHDOG_CRIT_FREE_GB (3)                     CRITICAL
#   backup-missing  after 16:30 IST and no verified dump from today             WARNING
# Once a day, after the login deadline and with everything fine, it sends one INFO "ready"
# message. If that message does not arrive by about 08:55, the server did not start (the
# watchdog cannot report its own absence). With ALGOT_HEARTBEAT_URL set (watchdog.env), each
# clean run also pings that URL (a dead-man's switch such as healthchecks.io), which alerts on
# its own when the pings stop. Optional; see docs/alerts.md.
#
# Failed systemd units (pre-open, backup, off-server copy) alert through OnFailure=, not here.
# The watchdog reads only; it never restarts anything. Exit 0 unless the script itself breaks.
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
host_dir="${ALGOT_HOST_DIR:-$here/../var}"
state="${ALGOT_WATCHDOG_STATE:-/var/lib/algot-watchdog}"
notify="${ALGOT_NOTIFY:-$here/notify.sh}"
container="${ALGOT_ENGINE_CONTAINER:-algot-engine-1}"
silent_min="${ALGOT_WATCHDOG_SILENT_MIN:-5}"
deadline="${ALGOT_WATCHDOG_LOGIN_DEADLINE:-0850}"; deadline_n=$((10#$deadline))
prompt="${ALGOT_WATCHDOG_LOGIN_PROMPT:-0835}"; prompt_n=$((10#$prompt))
backup_after="${ALGOT_WATCHDOG_BACKUP_AFTER:-1630}"; backup_after_n=$((10#$backup_after))
min_free="${ALGOT_WATCHDOG_MIN_FREE_GB:-8}"
crit_free="${ALGOT_WATCHDOG_CRIT_FREE_GB:-3}"
now="${ALGOT_WATCHDOG_NOW:-$(date +%s)}"   # epoch seconds; tests set it
if [[ -f "$host_dir/watchdog.env" ]]; then  # optional: ALGOT_HEARTBEAT_URL (not a secret, but private)
  heartbeat_url="$(grep -E '^ALGOT_HEARTBEAT_URL=' "$host_dir/watchdog.env" | tail -1 | cut -d= -f2-)"
fi
heartbeat_url="${ALGOT_HEARTBEAT_URL:-${heartbeat_url:-}}"

today="$(TZ=Asia/Kolkata date -d "@$now" +%F)"
hhmm="$((10#$(TZ=Asia/Kolkata date -d "@$now" +%H%M)))"
mkdir -p "$state/$today"
# keep a week of state
find "$state" -mindepth 1 -maxdepth 1 -type d -mtime +7 -exec rm -rf {} + 2>/dev/null || true

bad=()
# raise NAME SEVERITY MESSAGE: alert once a day per check
raise() {
  bad+=("$1")
  [[ -e "$state/$today/$1" ]] && return 0
  "$notify" "$2" "$3" || true
  : >"$state/$today/$1"
  rm -f "$state/$today/$1.cleared"
}
# resolve NAME MESSAGE: when a check that alerted today is fine again
resolve() {
  [[ -e "$state/$today/$1" && ! -e "$state/$today/$1.cleared" ]] || return 0
  "$notify" INFO "$2" || true
  : >"$state/$today/$1.cleared"
  rm -f "$state/$today/$1"
}

# ---- engine container
read -r status restarts < <(docker inspect -f '{{.State.Status}} {{.RestartCount}}' "$container" 2>/dev/null || echo "missing 0")
if [[ "$status" != running ]]; then
  raise engine-down CRITICAL "Engine container $container is $status. Check: sudo docker compose -f deploy/docker-compose.yml ps; docker logs --tail 50 $container"
else
  resolve engine-down "Engine container is running again."
fi
last_restarts="$(cat "$state/restarts" 2>/dev/null || echo "$restarts")"
if [[ "$status" == running && "$restarts" =~ ^[0-9]+$ && "$restarts" -gt "$last_restarts" ]]; then
  rm -f "$state/$today/engine-restart"   # every new restart is worth a message
  raise engine-restart WARNING "Engine container restarted (restart count $last_restarts -> $restarts). It resumes the day from the database; check the log for the cause."
fi
[[ "$restarts" =~ ^[0-9]+$ ]] && echo "$restarts" >"$state/restarts"

# ---- engine log heartbeat
newest="$(find "$host_dir/logs" -maxdepth 1 -type f -printf '%T@\n' 2>/dev/null | sort -rn | head -1)"
newest="${newest%.*}"
if [[ "$status" == running ]]; then
  if [[ -z "$newest" ]] || (( now - newest > silent_min * 60 )); then
    raise engine-silent CRITICAL "Engine log silent for over $silent_min min (heartbeat is every minute). The engine may be hung."
  else
    resolve engine-silent "Engine log is active again."
  fi
fi

# ---- trading day (NSE calendar from the image, once a day; on error assume a trading day)
if [[ -n "${ALGOT_WATCHDOG_TRADING_DAY:-}" ]]; then
  trading="$ALGOT_WATCHDOG_TRADING_DAY"
elif [[ -f "$state/$today/trading-day" ]]; then
  trading="$(cat "$state/$today/trading-day")"
else
  trading="$(docker compose -f "$here/docker-compose.yml" run --rm -T --entrypoint /app/.venv/bin/python jobs -c '
import sys
from datetime import date
from algot.marketdata.calendar import NseCalendar
print(1 if NseCalendar.load().day(date.fromisoformat(sys.argv[1]), "FO").is_trading else 0)
' "$today" 2>/dev/null | tail -1)"
  [[ "$trading" == 0 || "$trading" == 1 ]] || trading=1
  echo "$trading" >"$state/$today/trading-day"
fi

# ---- Kite login: the phone prompt, then the deadline
token_file="$host_dir/kite/kite-token.env"
login_ok=1
six_am="$(TZ=Asia/Kolkata date -d "$today 06:00" +%s)"
mtime="$(stat -c %Y "$token_file" 2>/dev/null || echo 0)"
login_link() {  # the Kite login address for the phone; empty without the API key file
  local key
  key="$(grep -E '^ALGOT_KITE_API_KEY=' "$host_dir/kite-api-key.env" 2>/dev/null | tail -1 | cut -d= -f2- | tr -d "\"' \r")"
  [[ "$key" =~ ^[A-Za-z0-9]+$ ]] && printf 'https://kite.zerodha.com/connect/login?v=3&api_key=%s' "$key"
}
if [[ "$trading" == 1 && "$hhmm" -ge "$prompt_n" && "$hhmm" -lt "$deadline_n" ]] &&
  (( mtime < six_am )) && [[ ! -e "$state/$today/login-prompt" ]]; then
  link="$(login_link)"
  "$notify" INFO "Kite login for today: ${link:-send /login to the bot for the link} . Log in on Zerodha's page, then send the bot the address you land on: /login <address>" || true
  : >"$state/$today/login-prompt"
fi
if [[ "$trading" == 1 && "$hhmm" -ge "$deadline_n" ]]; then
  if (( mtime < six_am )); then
    login_ok=0
    raise kite-login CRITICAL "No Kite login today by ${deadline:0:2}:${deadline:2:2} IST. Send /login to the bot (or run Kite-Login.cmd) now; the engine builds the universe at 09:00 and trades nothing without it."
  else
    resolve kite-login "Kite login received at $(TZ=Asia/Kolkata date -d "@$mtime" +%H:%M) IST."
  fi
fi

# ---- disk
free_gb="$(df -BG --output=avail "$host_dir" 2>/dev/null | tail -1 | tr -dc 0-9)"
free_gb="${free_gb:-0}"
if (( free_gb < crit_free )); then
  raise disk-critical CRITICAL "Only ${free_gb} GB free on $host_dir. Tick recording stops under 2 GB and backups refuse under 3 GB. Free space now."
elif (( free_gb < min_free )); then
  resolve disk-critical "Disk space is above ${crit_free} GB again (${free_gb} GB free)."
  raise disk WARNING "Only ${free_gb} GB free on $host_dir (warning under ${min_free} GB). Copy old tick files off or delete them."
else
  resolve disk-critical "Disk space is fine again (${free_gb} GB free)."
  resolve disk "Disk space is fine again (${free_gb} GB free)."
fi

# ---- today's backup
if [[ "$trading" == 1 && "$hhmm" -ge "$backup_after_n" ]]; then
  utc_day="$(date -u -d "@$now" +%Y%m%d)"
  if ! compgen -G "$host_dir/backups/algot-${utc_day}T*.dump" >/dev/null; then
    raise backup-missing WARNING "No database backup from today in $host_dir/backups after ${backup_after:0:2}:${backup_after:2:2} IST. Check: journalctl -u algot-backup-db"
  fi
fi

# ---- once-a-day ready message and the dead-man ping
if ((${#bad[@]} == 0)); then
  if [[ "$hhmm" -ge "$deadline_n" && ! -e "$state/$today/ready" ]]; then
    login_note="no trading today"
    [[ "$trading" == 1 && "$login_ok" == 1 ]] && login_note="Kite login $(TZ=Asia/Kolkata date -d "@$(stat -c %Y "$token_file")" +%H:%M)"
    "$notify" INFO "Ready: engine running, $login_note, ${free_gb} GB free." || true
    : >"$state/$today/ready"
  fi
  if [[ -n "$heartbeat_url" ]]; then
    curl -fsS --max-time 10 --retry 2 -o /dev/null "$heartbeat_url" || echo "watchdog: heartbeat ping failed" >&2
  fi
else
  echo "watchdog: not fine: ${bad[*]}" >&2
fi
exit 0
