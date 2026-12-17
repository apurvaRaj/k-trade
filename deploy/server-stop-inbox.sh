#!/usr/bin/env bash
# Stop this EC2 instance on Raj's Telegram /stopserver (ADR-0028). Run by
# algot-server-stop.service when the engine writes $ALGOT_HOST_DIR/login-inbox/server-stop.txt.
#
#   sudo ALGOT_HOST_DIR=/srv/algot deploy/server-stop-inbox.sh
#
# The engine has already refused the request while a position is open, and (without force) on
# a weekday between 09:00 and 15:40 IST. Here, without force, the host also refuses while a
# backup, off-server copy, pre-open step or Kite login unit is running, or while a jobs
# container (a backtest or data load) runs. It says what it does by Telegram *before* stopping,
# because the network goes with the server.
#
# The stop is EC2 StopInstances for this instance only (instance id from the metadata
# service), through the instance role (inline policy deploy/aws/self-stop-policy.json). No AWS
# keys on the server; the AWS CLI is the pinned image backup-offsite.sh uses. Never `shutdown`:
# the instance's shutdown behaviour (stop or terminate) is not verified, and the database and
# local backups live on its disk.
#
# A request older than ALGOT_STOP_MAX_AGE_S (300 s) is dropped.
# Exit 0 stopped, nothing to do, or refused (alerted); 1 the EC2 call failed (alerted).
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
host_dir="${ALGOT_HOST_DIR:-$here/../var}"
notify="${ALGOT_NOTIFY:-$here/notify.sh}"
docker_bin="${ALGOT_DOCKER:-docker}"
systemctl_bin="${ALGOT_SYSTEMCTL:-systemctl}"
curl_bin="${ALGOT_CURL:-curl}"
image="${ALGOT_AWS_CLI_IMAGE:-amazon/aws-cli:2.43.7@sha256:7c55c4b0a46756763006bc78766dcbcbb30f1642f26a5ec73b31af255bff12bd}"
region="${ALGOT_AWS_REGION:-ap-south-1}"
max_age="${ALGOT_STOP_MAX_AGE_S:-300}"
now="${ALGOT_STOP_NOW:-$(date +%s)}"   # epoch seconds; tests set it
inbox="$host_dir/login-inbox/server-stop.txt"

[[ -s "$inbox" ]] || exit 0
age=$((now - $(stat -c %Y "$inbox")))
mode="$(head -c 64 "$inbox" | head -1 | cut -d' ' -f1)"
rm -f "$inbox"   # one request, one try
if ((age > max_age)); then
  "$notify" WARNING "Server stop request from Telegram was $((age / 60)) min old and was dropped. Send /stopserver again." || true
  exit 0
fi
[[ "$mode" == "force" ]] && force=1 || force=0

# The same window the engine checks, in case the clock or the engine disagrees.
dow="$(TZ=Asia/Kolkata date -d "@$now" +%u)"
hhmm="$(TZ=Asia/Kolkata date -d "@$now" +%H%M)"
if ((force == 0 && dow <= 5 && 10#$hhmm >= 900 && 10#$hhmm < 1540)); then
  "$notify" WARNING "Server stop refused: market hours (weekdays 09:00 to 15:40 IST). Send /stopserver force to stop anyway." || true
  exit 0
fi

if ((force == 0)); then
  busy=()
  for unit in algot-backup-db.service algot-backup-offsite.service algot-preopen-nse.service \
              algot-preopen-kite.service algot-kite-login.service; do
    "$systemctl_bin" is-active --quiet "$unit" && busy+=("${unit%.service}")
  done
  jobs="$("$docker_bin" ps -q --filter label=com.docker.compose.service=jobs 2>/dev/null)"
  [[ -n "$jobs" ]] && busy+=("a jobs run (backtest or data load)")
  if ((${#busy[@]})); then
    list="$(printf '%s, ' "${busy[@]}")"
    "$notify" WARNING "Server stop refused: still running: ${list%, }. Try later, or send /stopserver force to stop anyway." || true
    exit 0
  fi
fi

instance="${ALGOT_INSTANCE_ID:-}"
if [[ -z "$instance" ]]; then
  token="$("$curl_bin" -sf -m 3 -X PUT http://169.254.169.254/latest/api/token \
    -H 'X-aws-ec2-metadata-token-ttl-seconds: 60')"
  instance="$("$curl_bin" -sf -m 3 -H "X-aws-ec2-metadata-token: $token" \
    http://169.254.169.254/latest/meta-data/instance-id)"
fi
if [[ ! "$instance" =~ ^i-[0-9a-f]{8,17}$ ]]; then
  "$notify" CRITICAL "Server stop failed: could not read this instance's id. Stop it in the EC2 console." || true
  exit 1
fi

when="$(TZ=Asia/Kolkata date -d "@$now" +%H:%M)"
"$notify" INFO "Stopping the server now ($instance, asked at $when IST$( ((force)) && echo ', forced')). It starts again at 08:30 on weekdays, with /startserver on the power bot, or from the EC2 console." || true

out="$("$docker_bin" run --rm --network host -e AWS_REGION="$region" "$image" \
  ec2 stop-instances --instance-ids "$instance" --output text 2>&1)"
rc=$?
if ((rc != 0)); then
  reason="$(printf '%s\n' "$out" | grep -E 'error|Error' | tail -1 | cut -c1-300)"
  "$notify" CRITICAL "Server stop failed (exit $rc): ${reason:-see journalctl -u algot-server-stop}. The server is still running; stop it in the EC2 console." || true
  exit 1
fi
exit 0
