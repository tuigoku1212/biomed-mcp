import asyncio
import time

import pytest

from biomed_mcp.ratelimit import RateLimiter


class FakeClock:
    """A controllable clock whose sleep() advances time instantly."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


async def test_spaces_back_to_back_calls():
    clock = FakeClock()
    limiter = RateLimiter(3, clock=clock, sleep=clock.sleep)

    for _ in range(4):
        await limiter.acquire()

    assert clock.sleeps == pytest.approx([1 / 3, 1 / 3, 1 / 3])


async def test_does_not_wait_when_calls_are_already_spread_out():
    clock = FakeClock()
    limiter = RateLimiter(3, clock=clock, sleep=clock.sleep)

    for _ in range(3):
        await limiter.acquire()
        clock.now += 1.0

    assert clock.sleeps == []


async def test_concurrent_callers_get_distinct_slots():
    delays: list[float] = []

    async def record(seconds: float) -> None:
        delays.append(seconds)

    limiter = RateLimiter(2, clock=lambda: 0.0, sleep=record)

    await asyncio.gather(*(limiter.acquire() for _ in range(4)))

    assert sorted(delays) == pytest.approx([0.5, 1.0, 1.5])


async def test_enforces_rate_with_the_real_clock():
    limiter = RateLimiter(20)  # 50 ms apart
    start = time.monotonic()

    for _ in range(3):
        await limiter.acquire()

    assert time.monotonic() - start >= 0.09


@pytest.mark.parametrize("rate", [0, -1])
def test_rejects_non_positive_rates(rate):
    with pytest.raises(ValueError, match="positive"):
        RateLimiter(rate)
