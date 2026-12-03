"""A tiny asyncio rate limiter.

NCBI asks clients to stay at or below 3 requests/second without an API key (10 with one).
:class:`RateLimiter` enforces that by handing out evenly spaced time slots: each caller reserves
the next free slot and sleeps until it arrives. Reservation happens without awaiting, so it is
safe under concurrent use within one event loop and holds no loop-bound primitives (it can be
shared across event loops, e.g. between tests).
"""

import asyncio
import time
from collections.abc import Awaitable, Callable


class RateLimiter:
    """Space calls at least ``1 / rate`` seconds apart."""

    def __init__(
        self,
        rate: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if rate <= 0:
            raise ValueError("rate must be positive")
        self.rate = rate
        self._interval = 1.0 / rate
        self._clock = clock
        self._sleep = sleep
        self._next_slot = float("-inf")

    async def acquire(self) -> None:
        """Wait until the caller may send its request."""
        now = self._clock()
        slot = max(now, self._next_slot)
        self._next_slot = slot + self._interval
        delay = slot - now
        if delay > 0:
            await self._sleep(delay)
