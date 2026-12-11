"""Engine process skeleton (M1): boot, take the single-engine lock, verify the schema, run
until stopped, shut down cleanly.

Start-up order matters: a new instance does nothing until it holds the lock. M4 adds
start-up reconciliation after the schema check and before any trading.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
from collections.abc import Callable
from enum import IntEnum

import psycopg
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from algot.clock import Clock, WallClock
from algot.engine.lock import EngineLock, LockLostError, LockNotAcquiredError
from algot.persistence.db import (
    SchemaNotCurrentError,
    assert_schema_current,
    create_db_engine,
    libpq_url,
)
from algot.settings import Settings

log = logging.getLogger(__name__)


class ExitCode(IntEnum):
    """Process exit codes. Anything but OK makes systemd restart the engine."""

    OK = 0
    CONFIG_ERROR = 2
    LOCK_NOT_ACQUIRED = 3
    LOCK_LOST = 4
    DATABASE_ERROR = 5
    SCHEMA_NOT_CURRENT = 6


class EngineApp:
    def __init__(
        self,
        settings: Settings,
        *,
        lock: EngineLock,
        db_engine: Engine,
        clock: Clock | None = None,
    ) -> None:
        self.settings = settings
        self.lock = lock
        self.db_engine = db_engine
        self.clock: Clock = clock or WallClock()
        self._lock_lost = asyncio.Event()

    async def before_order_call(self) -> None:
        """Gate in front of every broker order call (place, modify, cancel).

        Raises LockLostError if this engine no longer holds the single-engine lock. The caller
        must not make the call. A call already in flight when the lock is lost still has its
        result written; the next gate check then stops the engine.
        """
        try:
            await self.lock.check()
        except LockLostError:
            self._on_lock_lost()
            raise

    def _on_lock_lost(self) -> None:
        if not self._lock_lost.is_set():
            log.critical("engine lock lost: placing no further orders and exiting")
            self._lock_lost.set()

    async def _watch_lock(self) -> None:
        interval = self.settings.config.engine.lock_check_interval_seconds
        while True:
            await asyncio.sleep(interval)
            try:
                await self.lock.check()
            except LockLostError:
                self._on_lock_lost()
                return

    async def _heartbeat(self) -> None:
        interval = self.settings.config.engine.heartbeat_interval_seconds
        while True:
            log.info("engine heartbeat", extra={"at": self.clock.now().isoformat()})
            await asyncio.sleep(interval)

    async def run(self, stop: asyncio.Event) -> ExitCode:
        cfg = self.settings.config
        log.info(
            "engine starting",
            extra={"environment": cfg.environment, "config_hash": self.settings.config_hash},
        )
        try:
            await self.lock.acquire()
        except LockNotAcquiredError as exc:
            log.error("refusing to start: %s", exc)
            return ExitCode.LOCK_NOT_ACQUIRED
        except psycopg.Error as exc:
            log.error("refusing to start: database unreachable: %s", exc)
            return ExitCode.DATABASE_ERROR

        tasks: list[asyncio.Task[None]] = []
        try:
            try:
                revision = await asyncio.to_thread(assert_schema_current, self.db_engine)
            except SchemaNotCurrentError as exc:
                log.error("refusing to start: %s", exc)
                return ExitCode.SCHEMA_NOT_CURRENT
            except SQLAlchemyError as exc:
                log.error("refusing to start: database error: %s", exc)
                return ExitCode.DATABASE_ERROR
            log.info("engine ready", extra={"schema_revision": revision})

            tasks = [
                asyncio.create_task(self._watch_lock(), name="lock-watchdog"),
                asyncio.create_task(self._heartbeat(), name="heartbeat"),
            ]
            stop_wait = asyncio.create_task(stop.wait(), name="stop")
            lost_wait = asyncio.create_task(self._lock_lost.wait(), name="lock-lost")
            await asyncio.wait({stop_wait, lost_wait}, return_when=asyncio.FIRST_COMPLETED)
            stop_wait.cancel()
            lost_wait.cancel()
            if self._lock_lost.is_set():
                return ExitCode.LOCK_LOST
            log.info("engine stopping on request")
            return ExitCode.OK
        finally:
            for task in tasks:
                task.cancel()
            for task in tasks:
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            await self.lock.release()
            log.info("engine stopped")


def build_engine_app(settings: Settings) -> EngineApp:
    url = settings.require_database_url()
    return EngineApp(
        settings,
        lock=EngineLock(libpq_url(url)),
        db_engine=create_db_engine(url),
    )


def run_engine(
    settings: Settings, *, app_factory: Callable[[Settings], EngineApp] | None = None
) -> int:
    """Blocking entry point: run until SIGTERM or SIGINT, return the process exit code."""
    app = (app_factory or build_engine_app)(settings)

    async def _main() -> ExitCode:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        try:
            return await app.run(stop)
        finally:
            app.db_engine.dispose()

    return int(asyncio.run(_main()))
