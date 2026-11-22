"""Release browsers nobody is using.

A running profile costs memory and a display, so the API can stop it after a
configurable period without activity. "Activity" means a connection someone can
use: an external WebSocket client through the gatekeeper or a noVNC viewer.
While one is attached the profile is never idle; the clock starts when the last
one disconnects. Page actions and a successful launch also count, so a REST or
MCP caller is not cut off between two calls.

Stopping goes through ``BrowserLauncher.stop_profile``, the same graceful path
as the panel's Stop button, so cookies and open tabs are written to disk.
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
    """Thread-safe last-activity clock and noVNC viewer count per profile."""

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
    """Periodically stop profiles that have had no client for too long."""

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
        """Release every idle profile; return the names stopped this round."""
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
                # An attached client keeps the profile alive: reset the clock
                # instead of letting a long session look idle.
                if self._gatekeeper.external_count(name) > 0 or self._tracker.viewers(name) > 0:
                    self._tracker.touch(name)
                    continue
                last = self._tracker.last(name)
                if last is None:
                    # Started before the reaper existed (or just started):
                    # begin counting now rather than stopping it immediately.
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
                    # One broken round must not kill the loop for the rest of
                    # the process's life; the next sweep tries again.
                    logger.exception("Idle reaper sweep failed")
        except asyncio.CancelledError:
            logger.debug("Idle reaper cancelled")
            raise
