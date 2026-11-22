"""释放无人使用的浏览器。

一个运行中的 profile 会占用内存和显示资源，因此 API 可以在配置的静默期
（没有 activity）之后把它停掉。“Activity”指有人能实际使用的连接：通过
gatekeeper 接入的外部 WebSocket 客户端，或 noVNC 观看者。只要还有一个连接
附着，profile 就永远不会被视为 idle；计时从最后一个连接断开时开始。页面
操作和一次成功的启动也算 activity，这样 REST 或 MCP 调用者不会在两次调用
之间被切断。

停止走的是 ``BrowserLauncher.stop_profile``，与面板上的 Stop 按钮同一条
优雅退出路径，因此 cookie 和打开的标签页会被写入磁盘。
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from ...core.logging import get_logger

if TYPE_CHECKING:
    from .gatekeeper import Gatekeeper
    from .launcher import BrowserLauncher

logger = get_logger("browser.idle")


class ActivityTracker:
    """线程安全的每个 profile 最后 activity 时间与 noVNC 观看者计数。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last: dict[str, float] = {}
        self._viewers: dict[str, int] = {}

    def touch(self, name: str) -> None:
        with self._lock:
            self._last[name] = time.monotonic()

    def last(self, name: str) -> float | None:
        with self._lock:
            return self._last.get(name)

    def viewer_join(self, name: str) -> None:
        with self._lock:
            self._viewers[name] = self._viewers.get(name, 0) + 1

    def viewer_leave(self, name: str) -> None:
        with self._lock:
            remaining = self._viewers.get(name, 0) - 1
            if remaining > 0:
                self._viewers[name] = remaining
            else:
                self._viewers.pop(name, None)

    def viewers(self, name: str) -> int:
        with self._lock:
            return self._viewers.get(name, 0)

    def forget(self, name: str) -> None:
        with self._lock:
            self._last.pop(name, None)
            self._viewers.pop(name, None)


class IdleReaper:
    """周期性停止长时间没有客户端的 profile。"""

    def __init__(
        self,
        tracker: ActivityTracker,
        launcher: BrowserLauncher,
        gatekeeper: Gatekeeper,
        minutes: Callable[[], int],
        interval: float = 30.0,
    ) -> None:
        self._tracker = tracker
        self._launcher = launcher
        self._gatekeeper = gatekeeper
        self._minutes = minutes
        self._interval = interval
        self._task: asyncio.Task[None] | None = None

    async def sweep_once(self, now: float | None = None) -> list[str]:
        """释放所有 idle 的 profile；返回本轮停止的名称。"""
        limit = self._minutes()
        if limit <= 0:
            return []
        if now is None:
            now = time.monotonic()
        timeout = limit * 60

        try:
            names = self._launcher.running_profile_names()
        except Exception:
            logger.exception("Idle reaper could not list running profiles")
            return []

        released: list[str] = []
        for name in names:
            try:
                # 有客户端附着时 profile 必须保持存活：重置计时，
                # 避免长会话被误判为 idle。
                if self._gatekeeper.external_count(name) > 0 or self._tracker.viewers(name) > 0:
                    self._tracker.touch(name)
                    continue
                last = self._tracker.last(name)
                if last is None:
                    # 在 reaper 出现之前就已启动（或刚刚启动）：
                    # 从现在开始计时，而不是立刻停掉它。
                    self._tracker.touch(name)
                    continue
                if now - last < timeout:
                    continue
            except Exception:
                logger.exception("Idle reaper failed to inspect profile %s", name)
                continue

            try:
                # stop_profile 在内部等进程退出，放到线程里执行以免阻塞事件循环。
                await asyncio.to_thread(self._launcher.stop_profile, name)
                logger.info("Released idle profile: %s", name)
            except Exception:
                logger.exception("Idle reaper failed to stop profile %s", name)
            finally:
                self._tracker.forget(name)
            released.append(name)
        return released

    async def start(self) -> None:
        if self._task is not None:
            return
        self._task = asyncio.create_task(self._run(), name="idle-profile-reaper")
        logger.info("Idle reaper started (interval %ss)", self._interval)

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        logger.info("Idle reaper stopped")

    async def _run(self) -> None:
        try:
            while True:
                await asyncio.sleep(self._interval)
                try:
                    await self.sweep_once()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    # 单轮出错不能杀死循环、影响进程余下的生命周期；
                    # 下一轮巡检会重试。
                    logger.exception("Idle reaper sweep failed")
        except asyncio.CancelledError:
            logger.debug("Idle reaper cancelled")
            raise
