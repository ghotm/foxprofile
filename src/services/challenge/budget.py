"""按真实经过时间计量的 budget：一个 deadline，可切成若干步的额度。

router 交给每个 waiter 的是一个 ``Budget``，而不是裸的毫秒数；这样 waiter 可以用
``slice`` 切出一份子 budget，而整条链路仍共享同一个 deadline。``clock`` 可注入，
用于确定性测试；默认是 ``time.monotonic``，系统时间调整不会让它跳变。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable


class Budget:
    """从构造时刻起算的 deadline，单位是整毫秒。

    ``remaining`` 向下取整，因此绝不会报出调用方实际并不拥有的时间；结果在 0 处
    截断，过期的 budget 停在 0 而不会变成负数。
    """

    __slots__ = ("_clock", "_deadline", "_total_ms")

    def __init__(self, total_ms: int, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._total_ms = max(0, int(total_ms))
        self._deadline = clock() * 1000.0 + self._total_ms

    @property
    def total_ms(self) -> int:
        """构造时给出的总额度（毫秒）。``slice`` 切出的子 budget 是子额度。"""
        return self._total_ms

    def remaining(self) -> int:
        """剩余毫秒数，向下取整且永不为负。"""
        return max(0, int(self._deadline - self._clock() * 1000.0))

    def expired(self) -> bool:
        return self.remaining() <= 0

    def slice(self, ms: int) -> Budget:
        """切出一个最多 ``ms`` 毫秒的子 budget。

        子 budget 共享同一个 clock，并且同样受当前 budget 的 deadline 约束，
        因此永远不会比父 budget 活得更久。
        """
        return Budget(min(max(0, int(ms)), self.remaining()), clock=self._clock)

    async def sleep(self, ms: int) -> None:
        """睡 ``ms`` 毫秒，但绝不越过 deadline；已过期则立即返回。"""
        delay_ms = min(max(0, int(ms)), self.remaining())
        if delay_ms <= 0:
            return
        await asyncio.sleep(delay_ms / 1000.0)
