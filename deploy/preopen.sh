#!/usr/bin/env bash
# Pre-open data routine for the scheduled paper engine (ADR-0023).
#
# The engine builds the day's universe at session.universe_build (09:00 IST) and fails
# closed: an instrument-day without F&O ban, ASM/GSM and price-band evidence, or without
# history for RVOL, is not eligible (ADR-0019). This script loads what day D needs:
#
#   1. calendar-sync                       NSE calendar into trading_calendar (idempotent)
#   2. compliance-ban    for D             ban list for trade date D (NSE, evening of D-1)
#   3. compliance-bands  file dates S..P   sec_list of P applies to D; the universe also needs
#                                          P's own list (file P-1), so the last few sessions
#                                          are fetched and loaded (a first run or a missed
#                                          day would otherwise leave P without a band list)
#   4. compliance-surveillance --archive   NSE archive ASM/GSM lists REG1_IND<DDMMYY>.csv of
#                                          S..P (nsearchives.nseindia.com; the list dated P
#                                          applies to D). www.nseindia.com's API refuses the
#                                          VPS (HTTP 403), so the API snapshot is not used.
#   5. fo-membership     bhavcopy of P     F&O membership up to P
#   6. instruments-sync  for D             Kite instrument master (needs today's login)
#   7. backfill          P to P            previous session's 1-minute candles, all F&O members
#   8. compliance-coverage D to D          report; exits 1 while D still lacks evidence
#
# S is ALGOT_PREOPEN_LOOKBACK sessions back from P inclusive (default 5): files already on
# disk are not downloaded again and files already loaded are no-ops.
#
# Steps 1-5 use public NSE files only. Steps 6-7 need today's Kite login:
#   algot-jobs kite login --env paper --token-file /app/var/kite/kite-token.env
# Every step is safe to re-run. Run on the VPS (NSE refuses most cloud addresses):
#
#   ALGOT_HOST_DIR=/srv/algot deploy/preopen.sh                   # all steps, D = today (IST)
#   ALGOT_HOST_DIR=/srv/algot deploy/preopen.sh --nse             # steps 1-5 and 8
#   ALGOT_HOST_DIR=/srv/algot deploy/preopen.sh --kite            # steps 6-8
#   ALGOT_HOST_DIR=/srv/algot deploy/preopen.sh --all 2026-12-14  # an explicit day
#
# deploy/systemd/ runs --nse at 08:35 IST and --kite when the token file changes; the login
# itself stays manual.
#
# Exit status: 0 when every step passed, 1 when any step failed (the rest still run, so one
# NSE outage does not block the Kite steps), 2 when the Kite steps were asked for and there
# is no Kite login from today, 64 on a bad argument.
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
compose=(docker compose -f "$here/docker-compose.yml")
env_name="${ALGOT_PREOPEN_ENV:-paper}"
lookback="${ALGOT_PREOPEN_LOOKBACK:-5}"
[[ "$lookback" =~ ^[1-9][0-9]?$ ]] || { echo "ALGOT_PREOPEN_LOOKBACK must be 1-99" >&2; exit 64; }
mode=all
case "${1:-}" in
  --all | --nse | --kite) mode="${1#--}"; shift ;;
  -*) echo "usage: $0 [--all|--nse|--kite] [YYYY-MM-DD]" >&2; exit 64 ;;
esac
day="${1:-$(TZ=Asia/Kolkata date +%F)}"

run_job() { "${compose[@]}" run --rm -T jobs "$@"; }

# The previous session and the token check come from the image's own code, so the calendar
# and the freshness rule (written after 06:00 IST today) match the engine exactly.
info="$("${compose[@]}" run --rm -T --entrypoint /app/.venv/bin/python jobs -c '
import sys
from datetime import date, datetime, time
from pathlib import Path
from algot.clock import IST
from algot.engine.daily import REPO_ROOT, TOKEN_FRESH_FROM, read_access_token
from algot.marketdata.calendar import NseCalendar
from algot.settings import load_settings

d = date.fromisoformat(sys.argv[1])
cal = NseCalendar.load()
if not cal.day(d, "FO").is_trading:
    print(f"closed {d}")
    raise SystemExit(0)
s = load_settings(sys.argv[2], REPO_ROOT / "config")
p = Path(s.config.paper.kite_session_file)
p = p if p.is_absolute() else REPO_ROOT / p
fresh = read_access_token(p, fresh_after=datetime.combine(d, TOKEN_FRESH_FROM, tzinfo=IST))
prev = since = cal.previous_trading_day(d)
for _ in range(int(sys.argv[3]) - 1):
    since = cal.previous_trading_day(since)
print(prev, since, "token" if fresh else "no-token")
' "$day" "$env_name" "$lookback")" || { echo "preopen: could not read the calendar in the image" >&2; exit 1; }

read -r prev since token <<<"$info"
if [[ "$prev" == "closed" ]]; then
  echo "preopen: $day is not an F&O trading day; nothing to do"
  exit 0
fi
echo "preopen: $mode for day $day, previous session $prev (files from $since), Kite login from today: $token"

failed=()
# Every step leaves a PREOPEN_STEP event (start, end, result, checksums of the recent source
# files in the given data folders) so the day can be audited from the database. A failed audit
# write never changes the step's result or stops the routine.
step() {
  local name="$1" sources="$2"; shift 2
  local started rc=0 ended src_args=()
  local s
  for s in $sources; do src_args+=(--source "$s"); done
  echo "== $name"
  started="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  run_job "$@" || rc=$?
  ended="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  ((rc == 0)) || failed+=("$name")
  run_job data audit-step --env "$env_name" --step "$name" --day "$day" \
    --started "$started" --ended "$ended" --exit-code "$rc" "${src_args[@]}" \
    || echo "preopen: could not record the audit event for $name" >&2
}

if [[ "$mode" != kite ]]; then
  step calendar-sync           ""  data calendar-sync --env "$env_name"
  step compliance-ban          "compliance/fo_ban" data compliance-ban --env "$env_name" --download-from "$day" --download-to "$day"
  step compliance-bands        "compliance/price_bands" data compliance-bands --env "$env_name" --download-from "$since" --download-to "$prev"
  step compliance-surveillance "compliance/reg_ind" data compliance-surveillance --env "$env_name" --archive --download-from "$since" --download-to "$prev"
  step fo-membership           "bhavcopy_fo" data fo-membership --env "$env_name" --download-from "$prev" --download-to "$prev"
fi

if [[ "$mode" != nse ]]; then
  if [[ "$token" != "token" ]]; then
    echo "preopen: no Kite login from today in kite/kite-token.env. Log in, then run this again:" >&2
    echo "  docker compose -f deploy/docker-compose.yml run --rm jobs kite login --env $env_name --token-file /app/var/kite/kite-token.env" >&2
    exit 2
  fi
  step instruments-sync        ""  data instruments-sync --env "$env_name" --date "$day"
  step backfill                ""  data backfill --env "$env_name" --from "$prev" --to "$prev"
fi

step compliance-coverage     ""  data compliance-coverage --env "$env_name" --from "$day" --to "$day"

if ((${#failed[@]})); then
  echo "preopen: FAILED steps: ${failed[*]}. The engine will exclude instruments without evidence." >&2
  exit 1
fi
echo "preopen: all steps passed for $day"
