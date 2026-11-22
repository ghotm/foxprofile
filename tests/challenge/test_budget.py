"""Budget: deadline arithmetic, slicing and clamped sleeps.

The fake clock keeps the arithmetic deterministic; two tests use the real clock
only to prove that a request longer than the remaining budget is clamped.
"""

import asyncio
import time

from src.services.challenge.budget import Budget


def run(coro):
    return asyncio.run(coro)


class FakeClock:
    """A monotonic clock the test advances by hand."""

    def __init__(self, now: float = 0.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, ms: float) -> None:
        self.now += ms / 1000


def test_budget_counts_down_monotonically():
    b = Budget(total_ms=1000)
    first = b.remaining()
    time.sleep(0.02)
    assert b.remaining() < first
    assert b.remaining() <= 1000


def test_remaining_follows_the_clock_and_never_goes_negative():
    clock = FakeClock()
    b = Budget(total_ms=1000, clock=clock)
    assert b.remaining() == 1000
    clock.advance(250)
    assert b.remaining() == 750
    clock.advance(5000)
    assert b.remaining() == 0
    assert b.expired() is True


def test_zero_and_negative_totals_are_expired_immediately():
    assert Budget(total_ms=0).expired() is True
    assert Budget(total_ms=0).remaining() == 0
    assert Budget(total_ms=-50).remaining() == 0
    assert Budget(total_ms=50).expired() is False


def test_budget_expired_and_slice():
    b = Budget(total_ms=0)
    assert b.expired() is True
    assert b.slice(500).remaining() <= 500
    assert Budget(total_ms=1000).slice(200).remaining() <= 200


def test_slice_cannot_outlive_its_parent():
    clock = FakeClock()
    parent = Budget(total_ms=1000, clock=clock)
    assert parent.slice(5000).remaining() == 1000
    child = parent.slice(200)
    clock.advance(300)
    # The child's own 200 ms window is over; the parent still has 700 ms.
    assert child.expired() is True
    assert parent.remaining() == 700


def test_slice_of_an_expired_budget_is_expired():
    assert Budget(total_ms=0).slice(1000).expired() is True
    assert Budget(total_ms=0).slice(-100).remaining() == 0


def test_sleep_clamped_to_remaining_and_never_negative():
    # A 20 ms budget must not honour a 2000 ms request.
    b = Budget(total_ms=20)
    started = time.monotonic()
    run(b.sleep(2000))
    elapsed = time.monotonic() - started
    assert elapsed < 0.5
    assert b.remaining() == 0


def test_sleep_on_an_expired_budget_returns_immediately():
    started = time.monotonic()
    run(Budget(total_ms=0).sleep(1000))
    run(Budget(total_ms=0).sleep(-5))
    assert time.monotonic() - started < 0.05


def test_sleep_zero_and_negative_return_without_sleeping():
    clock = FakeClock()
    b = Budget(total_ms=1000, clock=clock)
    started = time.monotonic()
    run(b.sleep(0))
    run(b.sleep(-10))
    assert time.monotonic() - started < 0.05
    assert b.remaining() == 1000
