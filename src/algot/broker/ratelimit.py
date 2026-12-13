"""Client-side rate limiting in front of every broker call (NFR-06, NFR-11).

Kite Connect allows 10 order requests (place, modify, cancel) a second and 200 a minute, and
10 requests a second to its other endpoints. ``RateLimitedBroker`` wraps any ``OrderBroker``
with sliding-window limiters that stay under those limits: order calls need a slot in a
per-second and a per-minute window, reads (order book, trades, positions) in their own. A
call waits for a slot rather than failing, so a burst of exits is spread out, never dropped.

Time and sleep are injected so tests can run bursts without waiting.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable, Sequence

from algot.broker.orders import BrokerOrder, BrokerTrade, ModifyRequest, OrderBroker, OrderRequest


class SlidingWindowLimiter:
    """At most ``limit`` calls in any ``window`` seconds. ``acquire`` waits for a slot.

    Exact for any window position, unlike a token bucket whose banked tokens plus refill can
    exceed the limit inside one window.
    """

    def __init__(
        self,
        limit: int,
        window: float,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if limit < 1 or window <= 0:
            raise ValueError("limit must be at least 1 and window positive")
        self.limit = limit
        self.window = window
        self._monotonic = monotonic
        self._sleep = sleep
        self._calls: deque[float] = deque()
        self._lock = asyncio.Lock()
        self.waited = 0.0  # total seconds callers waited, for logs and tests

    async def acquire(self) -> None:
        async with self._lock:  # first come, first served
            while True:
                now = self._monotonic()
                while self._calls and self._calls[0] <= now - self.window:
                    self._calls.popleft()
                if len(self._calls) < self.limit:
                    self._calls.append(now)
                    return
                wait = self._calls[0] + self.window - now
                self.waited += wait
                await self._sleep(wait)


class RateLimitedBroker:
    """An ``OrderBroker`` that waits for rate-limit tokens before each call to ``inner``."""

    def __init__(
        self,
        inner: OrderBroker,
        *,
        orders_per_second: float,
        orders_per_minute: int,
        reads_per_second: float,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.inner = inner
        self.order_second = SlidingWindowLimiter(
            max(1, int(orders_per_second)), 1.0, monotonic=monotonic, sleep=sleep
        )
        self.order_minute = SlidingWindowLimiter(
            orders_per_minute, 60.0, monotonic=monotonic, sleep=sleep
        )
        self.reads = SlidingWindowLimiter(
            max(1, int(reads_per_second)), 1.0, monotonic=monotonic, sleep=sleep
        )

    async def _order_token(self) -> None:
        await self.order_minute.acquire()
        await self.order_second.acquire()

    async def place(self, req: OrderRequest) -> str:
        await self._order_token()
        return await self.inner.place(req)

    async def modify(self, broker_order_id: str, req: ModifyRequest) -> None:
        await self._order_token()
        await self.inner.modify(broker_order_id, req)

    async def cancel(self, broker_order_id: str) -> None:
        await self._order_token()
        await self.inner.cancel(broker_order_id)

    async def orders(self) -> Sequence[BrokerOrder]:
        await self.reads.acquire()
        return await self.inner.orders()

    async def trades(self) -> Sequence[BrokerTrade]:
        await self.reads.acquire()
        return await self.inner.trades()

    async def net_positions(self) -> dict[int, int]:
        await self.reads.acquire()
        return await self.inner.net_positions()


__all__ = ["RateLimitedBroker", "SlidingWindowLimiter"]
