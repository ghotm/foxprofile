from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING

from ..interfaces.protocols import IBrowserLauncher, IProfileManager, IProxyService
from .config import API_TOKEN, LOG_DIR, LOG_LEVEL
from .events import EventBus
from .logging import setup_logging

if TYPE_CHECKING:
    from ..services.browser.gatekeeper import Gatekeeper
    from ..services.browser.idle import ActivityTracker, IdleReaper
    from .settings import SettingsStore


class Container:
    def __init__(self) -> None:
        setup_logging(LOG_DIR, getattr(logging, LOG_LEVEL, logging.INFO))
        self._instances: dict = {}
        # The first API requests arrive on several worker threads at once; each
        # service must be built exactly once or they would hold separate state.
        self._lock = threading.RLock()

    def _get(self, key: str, build: Callable[[], object]):
        instance = self._instances.get(key)
        if instance is None:
            with self._lock:
                instance = self._instances.get(key)
                if instance is None:
                    instance = self._instances[key] = build()
        return instance

    @property
    def event_bus(self) -> EventBus:
        return self._get("eb", EventBus)

    @property
    def profile_manager(self) -> IProfileManager:
        from ..services.profile.manager import ProfileManager

        return self._get("pm", ProfileManager)

    @property
    def gatekeeper(self) -> Gatekeeper:
        """单端口 WS 守门代理；launcher 与 API lifespan 共用这一实例。"""
        from ..services.browser.gatekeeper import Gatekeeper

        return self._get("gk", lambda: Gatekeeper(API_TOKEN, self.activity))

    @property
    def browser_launcher(self) -> IBrowserLauncher:
        from ..services.browser.launcher import BrowserLauncher

        return self._get("bl", lambda: BrowserLauncher(self.gatekeeper, self.activity))

    @property
    def settings(self) -> SettingsStore:
        from .settings import SettingsStore

        return self._get("settings", SettingsStore)

    @property
    def activity(self) -> ActivityTracker:
        from ..services.browser.idle import ActivityTracker

        return self._get("activity", ActivityTracker)

    @property
    def idle_reaper(self) -> IdleReaper:
        """停掉长时间没有 WS 客户端、也没有 noVNC 观看者的 profile。"""
        from ..services.browser.idle import IdleReaper

        return self._get(
            "idle",
            lambda: IdleReaper(
                self.activity,
                self.browser_launcher,
                self.gatekeeper,
                lambda: self.settings.idle_release_minutes,
            ),
        )

    @property
    def proxy_service(self) -> IProxyService:
        from ..services.proxy.service import ProxyService

        return self._get("ps", ProxyService)
