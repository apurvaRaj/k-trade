"""Single-engine guard: a PostgreSQL session advisory lock on a dedicated connection.

Architecture v2.1 section 3 "Single engine instance" and ADR-015:
- The engine takes the lock at start-up and refuses to run without it.
- The lock lives exactly as long as its connection: if the process or the connection dies,
  PostgreSQL releases it, so a crashed engine never blocks its replacement.
- Before every order call the engine calls ``check()``. If the connection is gone, or no
  longer holds the lock, ``LockLostError`` is raised and the engine must place nothing
  further and exit so systemd restarts it cleanly.
- A second engine started by mistake cannot get the lock and exits at once.
"""

from __future__ import annotations

import asyncio
import logging

import psycopg

log = logging.getLogger(__name__)

# 'AlgoTEng' as a signed 64-bit integer: one engine per database.
ENGINE_LOCK_KEY = int.from_bytes(b"AlgoTEng", "big", signed=True)


class EngineLockError(Exception):
    """Base class for single-engine guard failures."""


class LockNotAcquiredError(EngineLockError):
    """Another engine holds the lock."""


class LockLostError(EngineLockError):
    """The lock connection died or the lock is no longer held. Stop placing orders."""


def _split_key(key: int) -> tuple[int, int]:
    """pg_locks shows a bigint advisory key as classid (high 32 bits) and objid (low 32 bits)."""
    unsigned = key & 0xFFFF_FFFF_FFFF_FFFF
    return unsigned >> 32, unsigned & 0xFFFF_FFFF


class EngineLock:
    def __init__(
        self,
        conninfo: str,
        *,
        key: int = ENGINE_LOCK_KEY,
        check_timeout_seconds: float = 2.0,
        connect_timeout_seconds: int = 5,
    ) -> None:
        self._conninfo = conninfo
        self._key = key
        self._check_timeout = check_timeout_seconds
        self._connect_timeout = connect_timeout_seconds
        self._conn: psycopg.AsyncConnection[tuple[object, ...]] | None = None
        self._lost = False

    @property
    def held(self) -> bool:
        return self._conn is not None and not self._lost

    @property
    def backend_pid(self) -> int | None:
        """Server process id of the lock connection (used by failure-injection tests)."""
        return None if self._conn is None else self._conn.info.backend_pid

    async def acquire(self) -> None:
        if self._conn is not None:
            raise EngineLockError("lock already acquired by this instance")
        conn = await psycopg.AsyncConnection.connect(
            self._conninfo,
            autocommit=True,
            application_name="algot-engine-lock",
            connect_timeout=self._connect_timeout,
        )
        try:
            cur = await conn.execute("SELECT pg_try_advisory_lock(%s)", (self._key,))
            row = await cur.fetchone()
        except BaseException:
            await conn.close()
            raise
        if row is None or row[0] is not True:
            holder = await self._holder_pid(conn)
            await conn.close()
            raise LockNotAcquiredError(
                f"another engine holds the single-engine lock (backend pid {holder})"
            )
        self._conn = conn
        self._lost = False
        log.info("engine lock acquired", extra={"lock_backend_pid": conn.info.backend_pid})

    async def _holder_pid(self, conn: psycopg.AsyncConnection[tuple[object, ...]]) -> int | None:
        classid, objid = _split_key(self._key)
        try:
            cur = await conn.execute(
                "SELECT pid FROM pg_locks WHERE locktype = 'advisory' AND granted "
                "AND classid = %s AND objid = %s AND objsubid = 1",
                (classid, objid),
            )
            row = await cur.fetchone()
        except psycopg.Error:
            return None
        return None if row is None else int(str(row[0]))

    async def check(self) -> None:
        """Raise LockLostError unless this instance still holds the lock right now."""
        if self._conn is None:
            raise LockLostError("engine lock was never acquired")
        if self._lost:
            raise LockLostError("engine lock was lost earlier")
        classid, objid = _split_key(self._key)
        try:
            cur = await asyncio.wait_for(
                self._conn.execute(
                    "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' "
                    "AND granted AND pid = pg_backend_pid() "
                    "AND classid = %s AND objid = %s AND objsubid = 1)",
                    (classid, objid),
                ),
                timeout=self._check_timeout,
            )
            row = await cur.fetchone()
        except (psycopg.Error, TimeoutError, OSError) as exc:
            self._lost = True
            raise LockLostError(f"engine lock connection failed: {exc!r}") from exc
        if row is None or row[0] is not True:
            self._lost = True
            raise LockLostError("engine lock is no longer held by this connection")

    async def release(self) -> None:
        conn, self._conn = self._conn, None
        if conn is None:
            return
        try:
            if not self._lost and not conn.closed:
                await conn.execute("SELECT pg_advisory_unlock(%s)", (self._key,))
        except psycopg.Error:
            log.warning("engine lock unlock failed; closing the connection releases it")
        finally:
            await conn.close()
            log.info("engine lock released")
