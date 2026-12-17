"""Engine process: boot, take the single-engine lock, verify the schema, run until stopped,
shut down cleanly.

Start-up order matters: a new instance does nothing until it holds the lock. The engine then
runs the scheduled daily session (``engine.daily``), whose own start-up reconciliation comes
before any entry, and the alert sender runs beside it. Paper and live run the same service
(ADR-0008); live refuses each day at the order-broker step and trades nothing before M6:
there is no Kite order adapter (ADR-0021).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
from collections.abc import Callable
from enum import IntEnum
from pathlib import Path
from typing import Any, Protocol

import psycopg
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from algot.alerts.sender import AlertSender, channel_from_settings
from algot.clock import Clock, WallClock
from algot.engine.lock import EngineLock, LockLostError, LockNotAcquiredError
from algot.engine.telegram_ops import TelegramOperator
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
    SESSION_ERROR = 7  # the trading service failed; a restart resumes the day's run


class Service(Protocol):
    """A long-running part of the engine (the daily session scheduler)."""

    async def run(self, stop: asyncio.Event) -> None: ...


class EngineApp:
    def __init__(
        self,
        settings: Settings,
        *,
        lock: EngineLock,
        db_engine: Engine,
        clock: Clock | None = None,
        service_factory: Callable[[EngineApp], Service] | None = None,
        alert_sender: AlertSender | None = None,
        telegram_operator: TelegramOperator | None = None,
    ) -> None:
        self.settings = settings
        self.lock = lock
        self.db_engine = db_engine
        self.clock: Clock = clock or WallClock()
        self._lock_lost = asyncio.Event()
        self._service_factory = service_factory
        self._alert_sender = alert_sender
        self._telegram_operator = telegram_operator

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
            if self._alert_sender is not None:
                poll = self.settings.config.alerts.poll_seconds
                tasks.append(asyncio.create_task(self._alert_sender.run(poll), name="alerts"))
            if self._telegram_operator is not None:
                tasks.append(
                    asyncio.create_task(self._telegram_operator.run(), name="telegram-commands")
                )
            service_stop = asyncio.Event()
            service: asyncio.Task[None] | None = None
            if self._service_factory is not None:
                svc = self._service_factory(self)
                service = asyncio.create_task(svc.run(service_stop), name="trading")
            stop_wait = asyncio.create_task(stop.wait(), name="stop")
            lost_wait = asyncio.create_task(self._lock_lost.wait(), name="lock-lost")
            waits: set[asyncio.Task[Any]] = {stop_wait, lost_wait}
            if service is not None:
                waits.add(service)
            await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
            stop_wait.cancel()
            lost_wait.cancel()
            service_failed = False
            if service is not None:
                service_stop.set()
                try:
                    timeout = self.settings.config.engine.shutdown_timeout_seconds
                    await asyncio.wait_for(asyncio.shield(service), timeout)
                except TimeoutError:
                    service.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await service
                except LockLostError:
                    self._on_lock_lost()
                except Exception:
                    log.exception("trading service failed")
                    service_failed = True
            if self._lock_lost.is_set():
                return ExitCode.LOCK_LOST
            if service_failed:
                return ExitCode.SESSION_ERROR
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


def _trading_service(app: EngineApp) -> Service:
    from algot.engine.daily import TradingDaemon

    return TradingDaemon(app.settings, app.db_engine, clock=app.clock, gate=app.before_order_call)


def build_engine_app(settings: Settings) -> EngineApp:
    url = settings.require_database_url()
    db_engine = create_db_engine(url)
    clock = WallClock()
    secrets = settings.secrets
    bot = secrets.telegram_bot_token.get_secret_value() if secrets.telegram_bot_token else None
    alerts = settings.config.alerts
    chat = (
        secrets.telegram_chat_id.get_secret_value()
        if secrets.telegram_chat_id
        else alerts.telegram_chat_id
    )
    sender = AlertSender(
        db_engine,
        channel_from_settings(bot, chat),
        now=clock.now,
        max_attempts=alerts.max_attempts,
        backoff_seconds=alerts.backoff_seconds,
        max_backoff_seconds=alerts.max_backoff_seconds,
    )
    operator = None
    if bot and chat and alerts.telegram_commands:
        operator = TelegramOperator(
            db_engine,
            bot_token=bot,
            chat_id=chat,
            now=clock.now,
            kite_api_key=secrets.kite_api_key.get_secret_value() if secrets.kite_api_key else None,
            login_inbox=Path(alerts.kite_login_inbox),
            server_stop_inbox=Path(alerts.server_stop_inbox),
        )
    trading = settings.config.environment in ("paper", "live")
    if not trading:
        log.warning("no trading service in %s mode", settings.config.environment)
    return EngineApp(
        settings,
        lock=EngineLock(libpq_url(url)),
        db_engine=db_engine,
        clock=clock,
        service_factory=_trading_service if trading else None,
        alert_sender=sender,
        telegram_operator=operator,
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
