from __future__ import annotations

import atexit
import contextlib
import json
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Any

from ...core import config
from ...core.logging import get_logger
from ...core.strings import get_string
from ...models.profile import Profile
from .control import TOKEN_HEADER
from .gatekeeper import Gatekeeper
from .process import spawn_browser, terminate, wait_for_exit

if TYPE_CHECKING:
    from .idle import ActivityTracker

logger = get_logger("browser.launcher")

_NOISY_PREFIXES = (
    "- [pid=",
    "console.error:",
    "Crash Annotation",
    "JavaScript error:",
    "WARNING: At least one completion condition",
)


def _host_without_port(value: str) -> str:
    """Host 部分：去掉 Host 头里的端口，IPv6 字面量加回方括号。"""
    value = value.strip()
    if value.startswith("["):
        end = value.find("]")
        return value[: end + 1] if end != -1 else value
    if value.count(":") == 1:
        host, _, port = value.partition(":")
        return host if port.isdigit() else value
    if value.count(":") > 1:
        # 裸 IPv6 字面量（例如 ::1）在 URL 里必须带方括号。
        return f"[{value}]"
    return value


def public_ws_url(name: str, token: str, host: str | None = None) -> str:
    """对外可连的 WS 入口地址（经过单端口守门代理）。

    host 优先级：显式参数 > FOXPROFILE_PUBLIC_WS_HOST > FOXPROFILE_API_HOST。
    profile 名与 token 都放进 URL，必须转义；端口固定为 FOXPROFILE_WS_PORT。
    """
    candidate = host or config.PUBLIC_WS_HOST or config.API_HOST or "127.0.0.1"
    hostname = _host_without_port(candidate)
    quoted_name = urllib.parse.quote(name, safe="")
    quoted_token = urllib.parse.quote(token, safe="")
    return f"ws://{hostname}:{config.WS_PORT}/p/{quoted_name}?token={quoted_token}"


class _LaunchResult:
    """Outcome of one launch, settled once the browser is ready or has failed."""

    def __init__(self) -> None:
        self.settled = threading.Event()
        self.ok = False
        self.error: str | None = None
        self._lock = threading.Lock()

    def settle(self, ok: bool, error: str | None = None) -> None:
        with self._lock:
            if self.settled.is_set():
                return
            self.ok = ok
            self.error = error
            self.settled.set()


class ProfileBusyError(Exception):
    """The profile's browser is running or another operation holds its data dir."""


class BrowserControlError(Exception):
    """A page action failed or the profile has no controllable browser."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


class BrowserLauncher:
    def __init__(
        self,
        gatekeeper: Gatekeeper | None = None,
        tracker: ActivityTracker | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._active_sessions: dict[str, subprocess.Popen] = {}
        self._stop_notifiers: dict[str, threading.Event] = {}
        self._launch_results: dict[str, _LaunchResult] = {}
        self._busy: set[str] = set()
        self._controls: dict[str, tuple[int, str]] = {}
        # noVNC endpoint per profile: (websockify port, per-profile token). The
        # token is never logged; the API's reverse proxy compares it.
        self._novnc: dict[str, tuple[int, str]] = {}
        # 单端口守门代理：launcher 把每个 profile 的上游 ws 地址注册进去。
        # 容器传入共享实例；单独构造时（测试、UI）自建一个未监听的。
        self._gatekeeper = gatekeeper if gatekeeper is not None else Gatekeeper(config.API_TOKEN)
        # Optional idle clock: touched when the browser reports ready.
        self._tracker = tracker
        # 显式占用：REST 调用方在外部操作期间占住 profile，与 gatekeeper
        # 的自动锁（外部客户端已连接）取并集。
        self._locks: set[str] = set()
        atexit.register(self.shutdown_all)

    @contextlib.contextmanager
    def exclusive(self, profile_name: str) -> Iterator[None]:
        """Hold a stopped profile's data dir; launches are refused meanwhile."""
        with self._lock:
            if profile_name in self._busy:
                raise ProfileBusyError(profile_name)
            proc = self._active_sessions.get(profile_name)
            if proc is not None and proc.poll() is None:
                raise ProfileBusyError(profile_name)
            self._busy.add(profile_name)
        try:
            yield
        finally:
            with self._lock:
                self._busy.discard(profile_name)

    # -- WebSocket 入口与锁 ------------------------------------------------

    def ws_url(self, profile_name: str, host: str | None = None) -> str | None:
        """对外 WS 入口地址；profile 未在守门代理注册时返回 None。"""
        if not self._gatekeeper.has_upstream(profile_name):
            return None
        return public_ws_url(profile_name, config.API_TOKEN, host)

    def novnc_endpoint(self, profile_name: str) -> tuple[int, str] | None:
        """该 profile 的 noVNC 入口 (websockify 端口, token)；不可用时 None。"""
        with self._lock:
            return self._novnc.get(profile_name)

    def is_locked(self, profile_name: str) -> bool:
        """显式占用或外部客户端已连接时为 True。"""
        with self._lock:
            explicit = profile_name in self._locks
        return explicit or self._gatekeeper.is_locked(profile_name)

    def lock(self, profile_name: str) -> bool:
        """显式占用 profile；返回合并后的锁状态。"""
        with self._lock:
            self._locks.add(profile_name)
        return self.is_locked(profile_name)

    def unlock(self, profile_name: str) -> bool:
        """释放显式占用；外部客户端仍连着时锁依旧为 True。"""
        with self._lock:
            self._locks.discard(profile_name)
        return self.is_locked(profile_name)

    def _unregister(self, profile_name: str) -> None:
        """撤销守门代理上的入口，并清掉显式占用（进程已不在）。"""
        self._gatekeeper.unregister(profile_name)
        with self._lock:
            self._locks.discard(profile_name)
            self._novnc.pop(profile_name, None)

    def wait_for_launch(self, profile_name: str, timeout: float) -> tuple[bool, str | None]:
        """Block until the latest launch of a profile is ready or has failed.

        Returns (ok, error). A launch still pending after `timeout` reports
        (False, "timeout") while the browser keeps starting in the background.
        """
        with self._lock:
            result = self._launch_results.get(profile_name)
        if result is None:
            return False, "No launch in progress"
        if not result.settled.wait(timeout):
            return False, "timeout"
        return result.ok, result.error

    def shutdown_all(self) -> None:
        with self._lock:
            names = list(self._active_sessions)
            for name, proc in list(self._active_sessions.items()):
                notifier = self._stop_notifiers.pop(name, None)
                if notifier:
                    notifier.set()
                terminate(proc, name)
            self._active_sessions.clear()
        for name in names:
            self._unregister(name)
        logger.info("All browser sessions terminated")

    def start_thread(
        self,
        profile: Profile,
        log_callback: Callable[[str], None],
        on_start: Callable[[], None] | None = None,
        on_ready: Callable[[], None] | None = None,
        on_stop: Callable[[], None] | None = None,
    ) -> bool:
        """Launch a profile's browser in the background.

        Returns False, without calling any callback, when the profile already
        has a browser. Otherwise returns True and later calls on_ready or
        on_stop, also when spawning fails. Raises ProfileBusyError while
        another launch or a stopped-profile operation holds the profile.
        """
        with self._lock:
            if profile.name in self._active_sessions:
                return False
            if profile.name in self._busy:
                raise ProfileBusyError(profile.name)
            # Reserve the profile until the process is registered, so two
            # concurrent launches cannot both spawn a browser.
            self._busy.add(profile.name)

        stop_event = threading.Event()
        notify_lock = threading.Lock()
        result = _LaunchResult()

        def notify_stopped() -> None:
            with notify_lock:
                if stop_event.is_set():
                    return
                stop_event.set()
                result.settle(False, "Browser exited before it was ready")
                with self._lock:
                    # A newer launch may already own this name; leave it alone.
                    owned = self._stop_notifiers.get(profile.name) is stop_event
                    if owned:
                        self._controls.pop(profile.name, None)
                        self._active_sessions.pop(profile.name, None)
                        self._stop_notifiers.pop(profile.name, None)
                if owned:
                    self._unregister(profile.name)
                log_callback(get_string("session_ended", name=profile.name))
                logger.info(f"Session ended for profile: {profile.name}")
                if on_stop:
                    on_stop()

        registered = False
        try:
            with self._lock:
                self._launch_results[profile.name] = result
            log_callback(get_string("starting_profile", name=profile.name, os=profile.os_type))
            logger.info(f"Starting browser for profile: {profile.name}")
            if on_start:
                on_start()

            try:
                proc = spawn_browser(profile)
                with self._lock:
                    self._active_sessions[profile.name] = proc
                    self._stop_notifiers[profile.name] = stop_event
                    self._busy.discard(profile.name)
                    registered = True

                threading.Thread(
                    target=self._monitor_process,
                    args=(proc, profile.name, log_callback, on_ready, notify_stopped, result),
                    daemon=True,
                ).start()
                threading.Thread(
                    target=wait_for_exit,
                    args=(proc, profile.name, notify_stopped),
                    daemon=True,
                ).start()
            except Exception as e:
                logger.exception(f"Error starting browser for {profile.name}: {e}")
                result.settle(False, str(e))
                with self._lock:
                    self._busy.discard(profile.name)
                log_callback(get_string("error_starting", error=e))
                if on_stop:
                    on_stop()
        finally:
            # Never keep the reservation when a callback raised before the
            # process was registered; the profile would stay busy for good.
            if not registered:
                with self._lock:
                    self._busy.discard(profile.name)
        return True

    def stop_profile(self, profile_name: str, timeout: int = 2) -> bool:
        with self._lock:
            if profile_name not in self._active_sessions:
                return False
            proc = self._active_sessions.pop(profile_name)
            notifier = self._stop_notifiers.pop(profile_name, None)
            self._controls.pop(profile_name, None)
        self._unregister(profile_name)
        if notifier:
            notifier.set()
        terminate(proc, profile_name, timeout)
        logger.info("Stopped browser for profile: %s", profile_name)
        return True

    def control(
        self,
        profile_name: str,
        action: str,
        params: dict[str, Any] | None = None,
        timeout: float = 60,
    ) -> Any:
        """Run a page action in a running profile's browser and return its result."""
        with self._lock:
            endpoint = self._controls.get(profile_name)
        if not self.is_running(profile_name):
            raise BrowserControlError("Browser is not running", status=409)
        if endpoint is None:
            # Process is up but has not announced its control channel yet.
            raise BrowserControlError("Browser is still starting", status=503)
        port, token = endpoint
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/action",
            data=json.dumps({"action": action, "params": params or {}}).encode(),
            headers={"Content-Type": "application/json", TOKEN_HEADER: token},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = json.loads(response.read())
        except urllib.error.HTTPError as e:
            body = json.loads(e.read() or b"{}")
            raise BrowserControlError(body.get("error", f"HTTP {e.code}"), status=e.code) from e
        except (urllib.error.URLError, TimeoutError) as e:
            raise BrowserControlError(f"Browser did not respond: {e}", status=504) from e
        return body["result"]

    def running_profile_names(self) -> set[str]:
        with self._lock:
            stale = [n for n, p in self._active_sessions.items() if p.poll() is not None]
            for n in stale:
                self._active_sessions.pop(n, None)
                self._stop_notifiers.pop(n, None)
                self._controls.pop(n, None)
            running = set(self._active_sessions.keys())
        for n in stale:
            self._unregister(n)
        return running

    def running_count(self) -> int:
        return len(self.running_profile_names())

    def is_running(self, profile_name: str) -> bool:
        with self._lock:
            if profile_name not in self._active_sessions:
                return False
            if self._active_sessions[profile_name].poll() is None:
                return True
            del self._active_sessions[profile_name]
            self._stop_notifiers.pop(profile_name, None)
            self._controls.pop(profile_name, None)
        self._unregister(profile_name)
        return False

    def _monitor_process(
        self,
        proc: subprocess.Popen,
        name: str,
        log_callback: Callable[[str], None],
        on_ready: Callable[[], None] | None,
        notify_stopped: Callable[[], None],
        result: _LaunchResult,
    ) -> None:
        ready_notified = False
        # WSURL 是完整可连地址（含 uuid 路径）；只有端口时先记下，
        # 到 BROWSER_STARTED 仍没有 URL 再用 127.0.0.1 兜底。
        ws_url: str | None = None
        ws_port: int | None = None
        try:
            if proc.stdout is None:
                return
            for line in iter(proc.stdout.readline, ""):
                msg = line.strip()
                if not msg:
                    continue
                if msg.startswith("WSURL:"):
                    ws_url = msg.removeprefix("WSURL:").strip() or None
                    if ws_url:
                        self._gatekeeper.register(name, ws_url)
                    continue
                if msg.startswith("WS:"):
                    try:
                        ws_port = int(msg.removeprefix("WS:"))
                    except ValueError:
                        logger.debug("[%s] %s", name, msg)
                    continue
                if msg.startswith("CONTROL:"):
                    # Holds the control token: never log this line.
                    _, port, token = msg.split(":", 2)
                    with self._lock:
                        self._controls[name] = (int(port), token)
                    continue
                if msg.startswith("NOVNC:"):
                    # Also holds a token: never log this line.
                    try:
                        _, port, token = msg.split(":", 2)
                        endpoint = (int(port), token)
                    except ValueError:
                        logger.debug("[%s] malformed NOVNC line", name)
                    else:
                        with self._lock:
                            self._novnc[name] = endpoint
                    continue
                if msg == "BROWSER_STARTED":
                    if ws_url is None and ws_port is not None:
                        ws_url = f"ws://127.0.0.1:{ws_port}/"
                        self._gatekeeper.register(name, ws_url)
                    result.settle(True)
                    if self._tracker is not None:
                        self._tracker.touch(name)
                    if not ready_notified:
                        ready_notified = True
                        if on_ready:
                            on_ready()
                    log_callback(get_string("browser_started"))
                    logger.info("Browser started for profile: %s", name)
                    continue
                if msg == "BROWSER_CLOSED":
                    logger.info("Browser close detected for profile: %s", name)
                    notify_stopped()
                    terminate(proc, name, timeout=1)
                    continue
                if msg.startswith("LAUNCH_FAILED:") or msg == "LAUNCH_CANCELLED":
                    result.settle(False, msg.removeprefix("LAUNCH_FAILED:").strip())
                    log_callback(f"[{name}] {msg}")
                    logger.warning("Launch failed for profile %s: %s", name, msg)
                    notify_stopped()
                    terminate(proc, name, timeout=1)
                    break
                if msg.startswith(_NOISY_PREFIXES):
                    logger.debug("[%s] %s", name, msg)
                    continue
                if len(msg) > 400:
                    msg = msg[:400] + "..."
                log_callback(f"[{name}] {msg}")
                logger.debug("[%s] %s", name, msg)
        except Exception as e:
            logger.exception("Monitor error for profile %s: %s", name, e)
            log_callback(f"[{name}] Monitor error: {e}")
        finally:
            if proc.stdout is not None:
                with contextlib.suppress(Exception):
                    proc.stdout.close()
