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
    assert files == ["${ALGOT_HOST_DIR:-../var}/kite-api-key.env"]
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
