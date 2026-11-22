"""A wall-clock budget: one deadline, sliced into per-step allowances.

The router hands every waiter a ``Budget`` instead of a bare millisecond count,
so a waiter can carve out a sub-budget (``slice``) and the whole chain still
shares one deadline. ``clock`` is injectable for deterministic tests; the
default is ``time.monotonic``, which no wall-clock adjustment can jump.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable


class Budget:
    """A deadline measured from construction, in whole milliseconds.

    ``remaining`` floors, so it never reports time the caller does not have;
    it is clamped at zero so an expired budget stays at zero instead of going
    negative.
    """

    __slots__ = ("_clock", "_deadline")

    def __init__(self, total_ms: int, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._deadline = clock() * 1000.0 + max(0, int(total_ms))

    def remaining(self) -> int:
        """Milliseconds left, floored and never negative."""
        return max(0, int(self._deadline - self._clock() * 1000.0))

    def expired(self) -> bool:
        return self.remaining() <= 0

    def slice(self, ms: int) -> Budget:
        """A sub-budget of at most ``ms`` that also ends with this one."""
        return Budget(min(max(0, int(ms)), self.remaining()), clock=self._clock)

    async def sleep(self, ms: int) -> None:
        """Sleep for ``ms``, but never past the deadline; expired returns at once."""
        delay_ms = min(max(0, int(ms)), self.remaining())
        if delay_ms <= 0:
            return
        await asyncio.sleep(delay_ms / 1000.0)
