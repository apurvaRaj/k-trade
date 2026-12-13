#!/usr/bin/env bash
# Container test: the compose `engine` service can read the Kite API key and the day's token
# file the way the paper engine does, never gets the API secret, and cannot write kite/.
# Uses throwaway dummy values in a temporary ALGOT_HOST_DIR; no real credentials. Runs in CI
# (image job) and locally: deploy/test-engine-kite.sh
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
host="$(mktemp -d)"
cleanup() { sudo_rm "$host"; }
sudo_rm() { rm -rf "$1" 2>/dev/null || sudo rm -rf "$1"; }
trap cleanup EXIT

# Dummy values only (not credentials).
printf 'ALGOT_KITE_API_KEY=dummy-key-for-container-test\n' >"$host/kite-api-key.env"
printf 'ALGOT_KITE_API_KEY=dummy-key-for-container-test\nALGOT_KITE_API_SECRET=dummy-secret-must-not-reach-engine\n' >"$host/kite.env"
mkdir -p "$host/kite" "$host/data"
printf 'ALGOT_KITE_ACCESS_TOKEN=dummy-token-for-container-test\n' >"$host/kite/kite-token.env"
chmod 0600 "$host/kite-api-key.env" "$host/kite.env" "$host/kite/kite-token.env"
chmod 0700 "$host/kite"
# As on the server: kite/ belongs to the image's algot user (uid 10001), owner-only.
if [[ "$(id -u)" == 0 ]]; then
  chown -R 10001:10001 "$host/kite" "$host/data"
else
  sudo chown -R 10001:10001 "$host/kite" "$host/data"
fi

export ALGOT_HOST_DIR="$host"
docker compose -f "$here/docker-compose.yml" run --rm --no-deps -T \
  --entrypoint /app/.venv/bin/python engine -c '
import os
from datetime import datetime, timedelta
from pathlib import Path

from algot.clock import IST
from algot.engine.daily import REPO_ROOT, read_access_token
from algot.settings import load_settings

s = load_settings("paper", REPO_ROOT / "config")
key = s.secrets.kite_api_key
assert key is not None and key.get_secret_value() == "dummy-key-for-container-test", "API key missing"
assert s.secrets.kite_api_secret is None, "the engine must not get the API secret"
assert "ALGOT_KITE_API_SECRET" not in os.environ, "the engine must not get the API secret"
assert "ALGOT_KITE_ACCESS_TOKEN" not in os.environ, "the token must come from the file"

# Same resolution as PaperEngine._token_from_file.
path = Path(s.config.paper.kite_session_file)
path = path if path.is_absolute() else REPO_ROOT / path
assert path == Path("/app/var/kite/kite-token.env"), path
fresh_after = datetime.now(IST) - timedelta(minutes=10)
token = read_access_token(path, fresh_after=fresh_after)
assert token == "dummy-token-for-container-test", "token file not readable"

try:
    (path.parent / "probe").write_text("x")
except OSError:
    pass
else:
    raise AssertionError("kite/ must be mounted read-only")
data = Path("/app/var/data/ticks")
data.mkdir(parents=True, exist_ok=True)
(data / "probe").write_text("x")  # tick recordings must be writable
print("engine container: API key present, no API secret, token file readable, kite/ read-only, data/ writable")
'
