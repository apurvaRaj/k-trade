"""The compose engine service is wired for the scheduled paper engine (ADR-0023).

The container test (deploy/test-engine-kite.sh, CI image job) proves the same at run time.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from algot.settings import PaperBrokerConfig

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "deploy" / "docker-compose.yml"
CONTAINER_ROOT = Path("/app")  # WORKDIR in deploy/Dockerfile; REPO_ROOT inside the image


def _services() -> dict[str, Any]:
    data = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    services: dict[str, Any] = data["services"]
    return services


def _env_files(service: dict[str, Any]) -> list[str]:
    out = []
    for entry in service.get("env_file", []):
        out.append(entry["path"] if isinstance(entry, dict) else entry)
    return out


def test_engine_gets_the_api_key_file_but_not_the_secret_file() -> None:
    engine = _services()["engine"]
    files = _env_files(engine)
    assert files == [
        "${ALGOT_HOST_DIR:-../var}/kite-api-key.env",
        "${ALGOT_HOST_DIR:-../var}/telegram.env",  # bot token and chat id, optional
    ]
    assert not any(f.endswith("/kite.env") for f in files)  # kite.env holds the API secret
    assert "ALGOT_KITE_API_SECRET" not in engine.get("environment", {})


def test_engine_mounts_kite_folder_read_only_where_the_token_file_is_read() -> None:
    engine = _services()["engine"]
    mounts = [v for v in engine.get("volumes", []) if "/app/var/kite" in v]
    assert mounts == ["${ALGOT_HOST_DIR:-../var}/kite:/app/var/kite:ro"]
    token_file = CONTAINER_ROOT / PaperBrokerConfig().kite_session_file
    assert token_file.parent == Path("/app/var/kite")


def test_jobs_service_shares_the_same_kite_folder() -> None:
    jobs = _services()["jobs"]
    assert "${ALGOT_HOST_DIR:-../var}/kite:/app/var/kite" in jobs["volumes"]


SYSTEMD = ROOT / "deploy" / "systemd"


def _unit(name: str) -> str:
    return (SYSTEMD / name).read_text(encoding="utf-8")


def test_preopen_timer_runs_the_nse_part_at_0835_ist() -> None:
    assert "OnCalendar=*-*-* 08:35:00 Asia/Kolkata" in _unit("algot-preopen-nse.timer")
    assert "ExecStart=@REPO@/deploy/preopen.sh --nse" in _unit("algot-preopen-nse.service")


def test_kite_part_watches_the_token_file_the_engine_reads() -> None:
    # Host side of the kite/ mount plus the file name of paper.kite_session_file.
    name = Path(PaperBrokerConfig().kite_session_file).name
    assert f"PathChanged=@HOST_DIR@/kite/{name}" in _unit("algot-preopen-kite.path")
    assert "ExecStart=@REPO@/deploy/preopen.sh --kite" in _unit("algot-preopen-kite.service")


def test_preopen_loads_surveillance_from_the_nse_archive_and_recent_band_lists() -> None:
    script = (ROOT / "deploy" / "preopen.sh").read_text(encoding="utf-8")
    assert (
        'compliance-surveillance --env "$env_name" --archive '
        '--download-from "$since" --download-to "$prev"' in script
    )
    assert 'compliance-bands --env "$env_name" --download-from "$since"' in script
    assert "--download\n" not in script  # the www.nseindia.com API refuses the VPS (403)


def test_engine_mounts_data_folder_read_write_for_tick_recordings() -> None:
    engine = _services()["engine"]
    mounts = [v for v in engine.get("volumes", []) if "/app/var/data" in v]
    assert mounts == ["${ALGOT_HOST_DIR:-../var}/data:/app/var/data"]  # no :ro
    from algot.settings import MarketDataConfig

    assert CONTAINER_ROOT / MarketDataConfig().data_dir == Path("/app/var/data")


def test_dashboard_service_is_read_only_off_by_default_and_not_the_engine_user() -> None:
    dash = _services()["dashboard"]
    assert dash["profiles"] == ["dashboard"]  # `up` does not start it
    assert dash.get("ports") is None  # host networking on loopback, nothing published
    assert dash["network_mode"] == "host"
    assert dash["read_only"] is True
    assert dash["command"][:2] == ["dashboard", "serve"]
    assert dash["command"][dash["command"].index("--host") + 1] == "127.0.0.1"
    url = dash["environment"]["ALGOT_DATABASE_URL"]
    assert url.startswith("postgresql://dashboard:")  # its own login, not algot
    assert ":?" not in url  # a required variable would break every compose command
    assert not _env_files(dash)  # no Kite key or token files
    assert not [v for v in dash.get("volumes", [])]


def test_engine_reads_the_optional_telegram_env_file() -> None:
    files = _services()["engine"]["env_file"]
    tg = [f for f in files if str(f["path"]).endswith("/telegram.env")]
    assert tg == [{"path": "${ALGOT_HOST_DIR:-../var}/telegram.env", "required": False}]


def test_every_ops_unit_alerts_on_failure_and_install_covers_them() -> None:
    for name in (
        "algot-preopen-nse.service",
        "algot-preopen-kite.service",
        "algot-backup-db.service",
        "algot-backup-offsite.service",
        "algot-watchdog.service",
    ):
        assert "OnFailure=algot-notify@%n.service" in _unit(name), name
    assert "OnSuccess=algot-backup-offsite.service" in _unit("algot-backup-db.service")
    assert "deploy/notify.sh CRITICAL" in _unit("algot-notify@.service")
    install = _unit("install.sh")
    for unit in SYSTEMD.glob("algot-*"):
        assert unit.name in install, unit.name
    assert "algot-watchdog.timer" in install.split("enable --now", 1)[1]


def test_watchdog_runs_through_market_hours_on_weekdays() -> None:
    timer = _unit("algot-watchdog.timer")
    assert "OnCalendar=Mon..Fri *-*-* 08:40..59/5:00 Asia/Kolkata" in timer
    assert "OnCalendar=Mon..Fri *-*-* 09..16:00/5:00 Asia/Kolkata" in timer


def test_jobs_container_has_a_memory_cap() -> None:
    """A research run once took 7 GB of the 8 GB server (15 Dec 2026); jobs are capped so
    only the job's own container can be OOM-killed, never the engine or PostgreSQL."""
    jobs = _services()["jobs"]
    assert jobs["mem_limit"] == "3g"
    assert jobs["memswap_limit"] == jobs["mem_limit"]
    assert "mem_limit" not in _services()["engine"]


def test_telegram_login_inbox_is_shared_by_engine_and_jobs_and_watched() -> None:
    """ADR-0026: the engine (no API secret) drops the request; the jobs container exchanges it."""
    from algot.settings import AlertsConfig

    inbox = CONTAINER_ROOT / AlertsConfig().kite_login_inbox
    assert inbox.parent == Path("/app/var/login-inbox")
    mount = "${ALGOT_HOST_DIR:-../var}/login-inbox:/app/var/login-inbox"
    assert mount in _services()["engine"]["volumes"]
    assert mount in _services()["jobs"]["volumes"]
    assert f"PathChanged=@HOST_DIR@/login-inbox/{inbox.name}" in _unit("algot-kite-login.path")
    assert "ExecStart=@REPO@/deploy/kite-login-inbox.sh" in _unit("algot-kite-login.service")
    assert "OnFailure=algot-notify@%n.service" in _unit("algot-kite-login.service")
    script = (ROOT / "deploy" / "kite-login-inbox.sh").read_text(encoding="utf-8")
    assert f"--request-file {inbox}" in script
    assert "algot-kite-login.path" in _unit("install.sh").split("enable --now", 1)[1]


def test_telegram_server_stop_inbox_is_in_the_shared_folder_and_watched() -> None:
    """ADR-0028: the engine drops /stopserver next to the login request; a host unit stops."""
    from algot.settings import AlertsConfig

    inbox = CONTAINER_ROOT / AlertsConfig().server_stop_inbox
    assert inbox.parent == Path("/app/var/login-inbox")
    assert f"PathChanged=@HOST_DIR@/login-inbox/{inbox.name}" in _unit("algot-server-stop.path")
    assert "ExecStart=@REPO@/deploy/server-stop-inbox.sh" in _unit("algot-server-stop.service")
    assert "OnFailure=algot-notify@%n.service" in _unit("algot-server-stop.service")
    script = (ROOT / "deploy" / "server-stop-inbox.sh").read_text(encoding="utf-8")
    assert f"login-inbox/{inbox.name}" in script
    assert "shutdown" not in script.split("set -uo pipefail", 1)[1]
    assert "algot-server-stop.path" in _unit("install.sh").split("enable --now", 1)[1]
