"""Single-engine guard with failure injection (architecture section 3, ADR-015, R-08).

Faults injected here:
- a second engine starting while one runs (in-process and as real processes);
- the lock connection killed by the server (pg_terminate_backend) while idle, and while a
  broker call is in flight;
- the engine process killed with SIGKILL (no clean shutdown).
"""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import psycopg
import pytest
from sqlalchemy import Engine, text

from algot.engine.app import EngineApp, ExitCode
from algot.engine.lock import (
    ENGINE_LOCK_KEY,
    EngineLock,
    EngineLockError,
    LockLostError,
    LockNotAcquiredError,
)
from algot.persistence import db as db_module
from algot.persistence.db import libpq_url
from algot.settings import Settings
from tests.conftest import REPO_ROOT

pytestmark = [pytest.mark.db, pytest.mark.req("A-SINGLE-ENGINE")]

# A test-only key, so these tests never collide with a real engine on the same server.
TEST_KEY = ENGINE_LOCK_KEY ^ 0x7E57


def _terminate(conninfo: str, pid: int | None) -> None:
    assert pid is not None
    with psycopg.connect(conninfo, autocommit=True) as admin:
        admin.execute("SELECT pg_terminate_backend(%s)", (pid,))


def _lock_holders(conninfo: str, key: int) -> int:
    unsigned = key & 0xFFFF_FFFF_FFFF_FFFF
    with psycopg.connect(conninfo, autocommit=True) as admin:
        row = admin.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted"
            " AND classid = %s AND objid = %s",
            (unsigned >> 32, unsigned & 0xFFFF_FFFF),
        ).fetchone()
    assert row is not None
    return int(row[0])


@pytest.fixture
def conninfo(db_url: str) -> str:
    return libpq_url(db_url)


@pytest.fixture
async def lock(conninfo: str) -> AsyncIterator[EngineLock]:
    lk = EngineLock(conninfo, key=TEST_KEY)
    yield lk
    await lk.release()


# ---------------------------------------------------------------- lock primitive


async def test_second_lock_is_refused(conninfo: str, lock: EngineLock) -> None:
    await lock.acquire()
    second = EngineLock(conninfo, key=TEST_KEY)
    with pytest.raises(LockNotAcquiredError, match=str(lock.backend_pid)):
        await second.acquire()
    assert not second.held
    await lock.check()  # the first holder is unaffected


async def test_lock_released_cleanly_can_be_retaken(conninfo: str, lock: EngineLock) -> None:
    await lock.acquire()
    with pytest.raises(EngineLockError, match="already acquired"):
        await lock.acquire()
    await lock.release()
    await lock.release()  # idempotent
    assert _lock_holders(conninfo, TEST_KEY) == 0
    other = EngineLock(conninfo, key=TEST_KEY)
    await other.acquire()
    await other.release()


async def test_check_before_acquire_fails(lock: EngineLock) -> None:
    with pytest.raises(LockLostError, match="never acquired"):
        await lock.check()


async def test_killed_lock_connection_is_detected_and_frees_the_lock(
    conninfo: str, lock: EngineLock
) -> None:
    await lock.acquire()
    _terminate(conninfo, lock.backend_pid)
    with pytest.raises(LockLostError, match="connection failed"):
        await lock.check()
    assert not lock.held
    with pytest.raises(LockLostError, match="lost earlier"):
        await lock.check()  # stays lost: never silently recovers
    replacement = EngineLock(conninfo, key=TEST_KEY)
    await replacement.acquire()  # the server released it when the connection died
    await replacement.release()


async def test_unlocked_but_connected_is_detected(conninfo: str, lock: EngineLock) -> None:
    """Defence in depth: the connection is alive but no longer holds the lock."""
    await lock.acquire()
    assert lock._conn is not None
    await lock._conn.execute("SELECT pg_advisory_unlock(%s)", (TEST_KEY,))
    with pytest.raises(LockLostError, match="no longer held"):
        await lock.check()


async def test_unreachable_database_raises_on_acquire() -> None:
    lk = EngineLock("postgresql://nobody@127.0.0.1:1/none", connect_timeout_seconds=1)
    with pytest.raises(psycopg.OperationalError):
        await lk.acquire()


# ---------------------------------------------------------------- engine behaviour


def _app(settings: Settings, conninfo: str, engine: Engine) -> EngineApp:
    return EngineApp(settings, lock=EngineLock(conninfo, key=TEST_KEY), db_engine=engine)


async def _wait_until_held(app: EngineApp, limit_seconds: float = 5.0) -> None:
    deadline = time.monotonic() + limit_seconds
    while not app.lock.held:
        if time.monotonic() > deadline:
            pytest.fail("engine never took the lock")
        await asyncio.sleep(0.02)


async def test_engine_boots_takes_lock_and_stops_cleanly(
    settings: Settings, conninfo: str, migrated_db: Engine
) -> None:
    app = _app(settings, conninfo, migrated_db)
    stop = asyncio.Event()
    task = asyncio.create_task(app.run(stop))
    await _wait_until_held(app)
    await app.before_order_call()
    stop.set()
    assert await asyncio.wait_for(task, 5) == ExitCode.OK
    assert _lock_holders(conninfo, TEST_KEY) == 0


async def test_second_engine_exits_at_once(
    settings: Settings, conninfo: str, migrated_db: Engine
) -> None:
    first = _app(settings, conninfo, migrated_db)
    stop = asyncio.Event()
    task = asyncio.create_task(first.run(stop))
    await _wait_until_held(first)
    second = _app(settings, conninfo, migrated_db)
    assert await asyncio.wait_for(second.run(asyncio.Event()), 5) == ExitCode.LOCK_NOT_ACQUIRED
    await first.before_order_call()  # first engine still trading
    stop.set()
    assert await asyncio.wait_for(task, 5) == ExitCode.OK


async def test_engine_exits_when_lock_connection_is_killed(
    settings: Settings, conninfo: str, migrated_db: Engine
) -> None:
    fast = settings.model_copy(
        update={
            "config": settings.config.model_copy(
                update={
                    "engine": settings.config.engine.model_copy(
                        update={"lock_check_interval_seconds": 0.05}
                    )
                }
            )
        }
    )
    app = _app(fast, conninfo, migrated_db)
    task = asyncio.create_task(app.run(asyncio.Event()))
    await _wait_until_held(app)
    _terminate(conninfo, app.lock.backend_pid)
    # The watchdog notices without any order call and the engine exits for a restart.
    assert await asyncio.wait_for(task, 5) == ExitCode.LOCK_LOST
    with pytest.raises(LockLostError):
        await app.before_order_call()


async def test_lock_lost_during_in_flight_order_call(
    settings: Settings, conninfo: str, migrated_db: Engine
) -> None:
    """Architecture: the in-flight call's result is still written; nothing further is placed;
    the engine exits; a new instance can then take over."""
    slow_watchdog = settings.model_copy(
        update={
            "config": settings.config.model_copy(
                update={
                    "engine": settings.config.engine.model_copy(
                        update={"lock_check_interval_seconds": 10}
                    )
                }
            )
        }
    )
    app = _app(slow_watchdog, conninfo, migrated_db)
    task = asyncio.create_task(app.run(asyncio.Event()))
    await _wait_until_held(app)

    broker_calls: list[str] = []

    async def fake_place(order: str) -> str:
        broker_calls.append(order)
        _terminate(conninfo, app.lock.backend_pid)  # fault injected mid-call
        await asyncio.sleep(0.05)
        return f"broker-id-for-{order}"

    await app.before_order_call()
    result = await fake_place("entry-1")
    # The result of the in-flight call is persisted even though the lock is gone.
    with migrated_db.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO events (type, payload, occurred_at) VALUES ('TEST_PLACE_RESULT',"
                " jsonb_build_object('broker_id', CAST(:r AS text)), now())"
            ),
            {"r": result},
        )

    # The next order is refused before it reaches the broker.
    with pytest.raises(LockLostError):
        await app.before_order_call()
    assert broker_calls == ["entry-1"]
    assert await asyncio.wait_for(task, 5) == ExitCode.LOCK_LOST

    with migrated_db.connect() as conn:
        stored = conn.execute(
            text(
                "SELECT payload->>'broker_id' FROM events WHERE type = 'TEST_PLACE_RESULT'"
                " ORDER BY id DESC LIMIT 1"
            )
        ).scalar_one()
    assert stored == "broker-id-for-entry-1"

    successor = _app(settings, conninfo, migrated_db)
    stop = asyncio.Event()
    successor_task = asyncio.create_task(successor.run(stop))
    await _wait_until_held(successor)
    stop.set()
    assert await asyncio.wait_for(successor_task, 5) == ExitCode.OK


async def test_engine_refuses_stale_schema(
    settings: Settings, conninfo: str, migrated_db: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(db_module, "head_revision", lambda: "9999")
    app = _app(settings, conninfo, migrated_db)
    assert await app.run(asyncio.Event()) == ExitCode.SCHEMA_NOT_CURRENT
    assert _lock_holders(conninfo, TEST_KEY) == 0  # released on the way out


async def test_engine_reports_unreachable_database(settings: Settings, migrated_db: Engine) -> None:
    app = EngineApp(
        settings,
        lock=EngineLock("postgresql://nobody@127.0.0.1:1/none", connect_timeout_seconds=1),
        db_engine=migrated_db,
    )
    assert await app.run(asyncio.Event()) == ExitCode.DATABASE_ERROR


# ---------------------------------------------------------------- real processes


@pytest.fixture
def engine_env(db_url: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("ALGOT_")}
    env["ALGOT_DATABASE_URL"] = db_url
    return env


def _start_engine(env: dict[str, str]) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-m", "algot.cli", "engine", "--env", "paper"],
        cwd=REPO_ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def _wait_for_output(proc: subprocess.Popen[str], needle: str, timeout: float = 15) -> str:
    assert proc.stdout is not None
    deadline = time.monotonic() + timeout
    seen = []
    while time.monotonic() < deadline:
        line = proc.stdout.readline()
        if not line:
            if proc.poll() is not None:
                break
            continue
        seen.append(line)
        if needle in line:
            return "".join(seen)
    pytest.fail(f"engine never logged {needle!r}; output:\n{''.join(seen)}")


@pytest.fixture
def running_engine(
    engine_env: dict[str, str], migrated_db: Engine
) -> Iterator[subprocess.Popen[str]]:
    proc = _start_engine(engine_env)
    try:
        _wait_for_output(proc, "engine ready")
        yield proc
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(10)
        if proc.stdout:
            proc.stdout.close()


def test_process_second_engine_exits_and_first_stops_on_sigterm(
    running_engine: subprocess.Popen[str], engine_env: dict[str, str], conninfo: str
) -> None:
    second = _start_engine(engine_env)
    out, _ = second.communicate(timeout=20)
    assert second.returncode == ExitCode.LOCK_NOT_ACQUIRED, out
    assert "another engine holds the single-engine lock" in out

    running_engine.send_signal(signal.SIGTERM)
    assert running_engine.wait(15) == ExitCode.OK
    assert _lock_holders(conninfo, ENGINE_LOCK_KEY) == 0


def test_process_sigkill_releases_lock_for_replacement(
    running_engine: subprocess.Popen[str], engine_env: dict[str, str]
) -> None:
    running_engine.kill()  # no clean shutdown, no unlock
    running_engine.wait(10)
    replacement = _start_engine(engine_env)
    try:
        _wait_for_output(replacement, "engine ready")
        replacement.send_signal(signal.SIGTERM)
        assert replacement.wait(15) == ExitCode.OK
    finally:
        if replacement.poll() is None:
            replacement.kill()
        replacement.wait(10)
        if replacement.stdout:
            replacement.stdout.close()


def test_cli_engine_without_database_url_is_a_config_error(tmp_path: Path) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("ALGOT_")}
    proc = subprocess.run(
        [sys.executable, "-m", "algot.cli", "engine", "--env", "paper"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == ExitCode.CONFIG_ERROR
    assert "ALGOT_DATABASE_URL" in proc.stderr
