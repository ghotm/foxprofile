import asyncio
import contextlib
import os
import signal
import sys
from typing import Any

sys.path.insert(
    0,
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
)

from camoufox.async_api import AsyncCamoufox
from camoufox.utils import launch_options
from camoufox.virtdisplay import VirtualDisplay
from playwright.async_api import async_playwright

from src.core import config
from src.core.config import DATA_DIR, HEADLESS, NOVNC_RESOLUTION, RESTORE_TABS
from src.models.profile import Profile
from src.services.browser import control, novnc, session
from src.services.browser import display as xvfb
from src.services.browser.captcha import addons_for
from src.services.browser.fingerprint import display_geometry, load_or_create
from src.services.browser.novnc import NovncHandles
from src.services.browser.ws_launch import WsServer, build_server_options, spawn_server
from src.services.proxy.geo_check import requests_proxy_url
from src.utils.proxy_parser import parse_proxy

_shutdown = asyncio.Event()

# How often the open tabs are snapshotted. The browser is stopped by killing
# this process, so whatever was saved last is what the next launch reopens.
TAB_SNAPSHOT_SECONDS = 2.0


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _safe_print(message: str) -> None:
    try:
        print(message, flush=True)
    except UnicodeEncodeError:
        fallback = (message + "\n").encode("utf-8", errors="replace")
        sys.stdout.buffer.write(fallback)
        sys.stdout.flush()


def _compact_error(exc: Exception, limit: int = 700) -> str:
    text = " ".join(str(exc).split())
    if "Call log:" in text:
        text = text.split("Call log:", 1)[0].strip()
    if len(text) > limit:
        return text[:limit] + "..."
    return text


def _setup_signals(loop: asyncio.AbstractEventLoop) -> None:
    try:
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, _shutdown.set)
    except NotImplementedError:
        pass


def _open_urls(context: object) -> list[str]:
    return [p.url for p in context.pages if not p.is_closed()]


def own_page_index(pages: list) -> int | None:
    """Index of the tab the runner opened for itself, None when it must open one.

    A shared persistent context may already hold pages created by external
    clients; the one the runner creates first is at index 0 at startup.
    """
    return 0 if pages else None


def session_ended(page_count: int) -> bool:
    """The shared context is gone once its last page closes (spike ws6)."""
    return page_count == 0


def watch_session(browser: object, context: object, close_event: asyncio.Event) -> bool:
    """Install the close hooks, reporting whether the session is still alive.

    Returns False when the browser has already disconnected or the context no
    longer has an open page. Those closes happened before the listeners existed,
    so the event they set would never fire and the runner would wait forever.
    """
    close_event.clear()

    def on_page_close(_page: object) -> None:
        # The context disappears with its last page; it cannot be replaced,
        # only stopped (spike ws6).
        open_pages = [p for p in context.pages if not p.is_closed()]
        if session_ended(len(open_pages)):
            close_event.set()

    def watch(page: object) -> None:
        page.on("close", on_page_close)

    for page in context.pages:
        watch(page)
    context.on("page", watch)
    context.on("close", lambda: close_event.set())
    browser.on("disconnected", lambda _browser: close_event.set())

    if not browser.is_connected():
        return False
    return any(not page.is_closed() for page in context.pages)


async def restore_tabs(context: object, urls: list[str]) -> int:
    """Reopen saved tabs: the first in the existing blank tab, the rest in new ones.

    Waits only for navigation to commit, so a slow site does not hold up the
    launch; a tab that fails to load stays open on whatever it reached.
    """
    if not urls:
        return 0
    first = context.pages[0] if context.pages else await context.new_page()
    pages = [first] + [await context.new_page() for _ in urls[1:]]

    async def go(page: object, url: str) -> None:
        try:
            await page.goto(url, wait_until="commit", timeout=15_000)
        except Exception as e:
            _safe_print(f"Could not restore tab {url}: {_compact_error(e, 120)}")

    await asyncio.gather(*(go(p, u) for p, u in zip(pages, urls, strict=True)))
    await pages[0].bring_to_front()
    return len(urls)


async def snapshot_tabs(context: object, profile_dir: str, stop: asyncio.Event) -> None:
    """Save the open tabs whenever they change, until `stop` is set."""
    last: list[str] = []
    while not stop.is_set():
        # asyncio.TimeoutError, not the builtin: they only became one in 3.11.
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=TAB_SNAPSHOT_SECONDS)
        if stop.is_set():
            # The last tab closing ends the session; keep the previous snapshot
            # instead of saving the now-empty window.
            return
        urls = session.restorable(_open_urls(context))
        if urls and urls != last and session.save(profile_dir, urls):
            last = urls


def geo_overrides(timezone: str, locale: str) -> dict:
    """Launch options that pin the timezone / locale instead of following the IP.

    Camoufox's geoip only fills in the timezone and locale when they are unset
    (setdefault for the config key, and `locale=` is applied after geoip), so the
    pinned values win while geolocation and the WebRTC IP still follow the proxy.
    """
    options: dict = {}
    if timezone:
        options["config"] = {"timezone": timezone}
    if locale:
        options["locale"] = locale
    return options


def _apply_click_stealth(options: dict, profile: Profile) -> dict:
    """开启 click_stealth 时给启动参数注入 forceScopeAccess。

    forceScopeAccess 让 page.evaluate 在 system principal 的沙箱里执行，
    才能读到 closed shadow root（Element.shadowRootUnl）。它同时让页面上的
    求值代码带上 chrome 权限，所以只在 per-profile 显式开启时注入；
    开关关闭时原样返回，不新增任何键。
    """
    if not getattr(profile, "click_stealth", False):
        return options
    merged = dict(options)
    # 权限提升会让 Camoufox 发出 LeakWarning，这个键明确表示已知情。
    merged["i_know_what_im_doing"] = True
    # 已有的 config 键必须保留（例如 geo_overrides 里的 timezone）。
    merged["config"] = {**(merged.get("config") or {}), "forceScopeAccess": True}
    return merged


def exit_ip(proxy_str: str) -> str:
    """The exit IP Camoufox's geoip should use, looked up with DNS through the proxy.

    With `geoip=True` Camoufox looks it up itself, and for a socks5:// or
    socks4:// proxy that resolves the lookup hosts with the machine's own
    resolver at every launch.
    """
    from camoufox.ip import public_ip

    try:
        return public_ip(requests_proxy_url(proxy_str))
    except Exception as e:
        # The raw error is a urllib3 retry chain (class names, object addresses,
        # the lookup host); log it, but report something a user can act on.
        if not proxy_str or proxy_str == "None":
            raise
        _safe_print(f"Exit IP lookup failed: {_compact_error(e, 300)}")
        parsed = parse_proxy(proxy_str)
        server = parsed["server"].split("://", 1)[-1] if parsed else "the proxy"
        raise ProxyUnreachable(f"no internet connection through proxy {server}") from e


class ProxyUnreachable(RuntimeError):
    pass


def stable_locale(profile_dir: str, ip: str) -> str:
    """The locale for `ip`, kept per profile while the IP stays in one country.

    Left to geoip, Camoufox would pick a new locale for the country on every launch.
    """
    from camoufox.geolocation import get_geolocation

    from chrome_engine.geo import remembered_locale

    locale = get_geolocation(ip).locale
    return remembered_locale(profile_dir, locale.region, locale.as_string)


def pin_geoip_locale(locale: str) -> None:
    """Make Camoufox's geoip draw `locale` instead of a random one for the IP's country.

    Passing `locale=` is not enough: geoip still draws at random and fills the
    locale keys with setdefault, and `locale=` only overwrites the script when
    its own locale has one. Keeping zh-HK after a draw of en-Latn-HK would
    present zh-Latn-HK. This runner is one process per profile, so the patch
    only affects this launch.
    """
    from camoufox.locales import SELECTOR, normalize_locale

    pinned = normalize_locale(locale)
    SELECTOR.from_region = lambda region: pinned


def novnc_screen(fingerprint_data: dict[str, Any] | None) -> str:
    """noVNC 虚拟屏尺寸，优先级：显式环境变量 > 指纹推导 > 配置默认值。

    Xvfb 屏必须等于指纹声明的设备像素（screen CSS * devicePixelRatio），
    否则浏览器外框比屏大，noVNC 里只能看到被裁掉的一部分。显式设置
    ``FOXPROFILE_NOVNC_RESOLUTION`` 的用户仍按自己的值来；只有环境变量
    没设置（或为空）时才信任指纹，指纹不可用时回退到 ``NOVNC_RESOLUTION``。
    """
    explicit = os.environ.get("FOXPROFILE_NOVNC_RESOLUTION", "").strip()
    if explicit:
        return explicit
    return display_geometry(fingerprint_data) or NOVNC_RESOLUTION or "1280x800x24"


def load_profile(profile_name: str) -> Profile:
    """The stored profile, or a bare one when profiles.json has no entry (tests)."""
    try:
        from src.services.profile.manager import ProfileManager

        profile = ProfileManager().profiles.get(profile_name)
    except Exception as e:
        _safe_print(f"Could not load profile {profile_name}: {_compact_error(e, 160)}")
        profile = None
    return profile or Profile(name=profile_name)


def humanize_browser(browser: object, os_type: str) -> None:
    """Make this client's input human; camoufox runs it in the driver process.

    ``attach`` takes the raw setting and normalizes it itself, so passing the
    result of ``normalize_humanize(True)`` would make it normalize twice and
    raise. A build without the humanize module leaves input raw: stealth is
    weaker, but that is not a reason to refuse the launch.
    """
    try:
        from camoufox.humanize import attach
    except ImportError:
        _safe_print("humanize is unavailable in this camoufox build; input stays raw")
        return
    attach(browser, True, os_type)


def announce_ws_url(ws_server: WsServer) -> None:
    """Forward the launch server's full endpoint, right after its port.

    The port alone cannot be turned into a connectable address: playwright
    binds localhost (IPv6 ``[::1]`` on many hosts) and the path carries a
    per-launch uuid. ``spawn_server`` printed ``WS:<port>`` already; this
    line carries the URL its clients must use verbatim.
    """
    _safe_print(f"WSURL:{ws_server.ws_url}")


async def run_ws(
    profile_name: str,
    proxy_str: str,
    os_type: str,
    timezone: str = "",
    locale: str = "",
) -> int:
    """Run a profile on a shared persistent launch server (server mode).

    The runner is one client of that server; external clients attach through
    the gatekeeper. Closing the last page takes the shared context down, so
    the runner stops the server itself, which flushes the profile to disk.
    """
    profile = load_profile(profile_name)
    profile_dir = os.path.join(os.getcwd(), DATA_DIR, profile_name)
    _safe_print(f"Starting browser for {profile_name}...")

    display = None
    ws_server = None
    novnc_handles: NovncHandles | None = None
    try:
        # Blocking (up to ~30 s over a slow proxy), so off the event loop.
        ip = await asyncio.to_thread(exit_ip, proxy_str)
        await asyncio.to_thread(xvfb.sweep_stale)
        # 指纹加载提前到这里：noVNC 的屏尺寸由它推导，同一次结果随后交给启动
        # 参数，避免为了算尺寸多读一遍（首次启动也不能生成两份指纹）。
        fingerprint_data = load_or_create(profile_dir, os_type)
        # noVNC watches a real window; the default 1x1 screen only hides one.
        # 屏比指纹声明的设备像素小时窗口会被裁掉，所以尺寸按指纹推导。
        if profile.novnc:
            screen = novnc_screen(fingerprint_data)
            display = VirtualDisplay(screen=screen)
        else:
            screen = None
            display = VirtualDisplay()
        virtual_display = display.get()
        if profile.novnc:
            novnc_handles = novnc.spawn(virtual_display, screen)
            # The launcher registers this endpoint and the panel links to it.
            _safe_print(f"NOVNC:{novnc_handles.web_port}:{novnc_handles.token}")
            xvfb.record(display.proc.pid, virtual_display, extra_pids=novnc_handles.pids)
        else:
            xvfb.record(display.proc.pid, virtual_display)

        launch_config = {
            "headless": False,
            "os": os_type,
            "fingerprint": fingerprint_data,
            "virtual_display": virtual_display,
            "addons": addons_for(profile),
            # 恒开主世界：内置挑战求解器（ALTCHA/Friendly/CAP/Turnstile）用 ``mw:``
            # 前缀读页面里的 JS 对象，而 Camoufox 只在 ``main_world_eval`` 为真时才允许
            # 主世界脚本。它只是「允许」：没加前缀的 evaluate 仍走隔离世界，所以公开的
            # evaluate 动作行为不变；此前绑在 captcha 开关上，导致不开插件就解不了挑战。
            "main_world_eval": True,
            "geoip": ip,
            **geo_overrides(timezone, locale),
        }
        if not locale:
            launch_config["locale"] = await asyncio.to_thread(stable_locale, profile_dir, ip)
        pin_geoip_locale(launch_config["locale"])
        proxy_config = parse_proxy(proxy_str)
        if proxy_config:
            launch_config["proxy"] = proxy_config

        launch_config = _apply_click_stealth(launch_config, profile)
        options = build_server_options(
            launch_options(**launch_config), profile_dir, virtual_display
        )
        ws_server = await spawn_server(profile_name, options, _safe_print)

        async with async_playwright() as pw:
            browser = await pw.firefox.connect(ws_server.ws_url)
            # Before the own page exists, so the context's "page" event
            # humanizes it like every page created later.
            humanize_browser(browser, os_type)
            if not browser.contexts:
                raise RuntimeError("the launch server started no persistent context")
            context = browser.contexts[0]

            index = own_page_index(context.pages)
            own_page = context.pages[index] if index is not None else await context.new_page()

            if RESTORE_TABS:
                restored = await restore_tabs(context, session.load(profile_dir))
                if restored:
                    _safe_print(f"Restored {restored} tab(s)")

            close_event = asyncio.Event()
            if not watch_session(browser, context, close_event):
                # The session's last page (or the browser itself) went away
                # while the launch was still setting up: waiting for a close
                # that already happened would block the runner forever.
                _safe_print("BROWSER_CLOSED")
                return 0

            control_runner, port, token = await control.serve(
                context,
                initial_page=own_page,
                captcha=profile.captcha,
                click_stealth=profile.click_stealth,
            )
            _safe_print(f"CONTROL:{port}:{token}")
            # Only now is the URL safe to publish: the launcher registers it in
            # the gatekeeper and external clients may connect the moment they
            # see it. Before the listeners above, such a client could close the
            # last page and the runner would never notice.
            announce_ws_url(ws_server)
            # CONTROL must precede BROWSER_STARTED: the launcher reports the
            # profile ready on BROWSER_STARTED and callers may control it at once.
            _safe_print("BROWSER_STARTED")

            snapshot_task = (
                asyncio.create_task(snapshot_tabs(context, profile_dir, close_event))
                if RESTORE_TABS
                else None
            )
            close_task = asyncio.create_task(close_event.wait())
            shutdown_task = asyncio.create_task(_shutdown.wait())
            done, pending = await asyncio.wait(
                [close_task, shutdown_task],
                return_when=asyncio.FIRST_COMPLETED,
            )

            if close_task in done:
                _safe_print("BROWSER_CLOSED")
            elif RESTORE_TABS:
                # Graceful shutdown (signal): the tabs are still open, save them.
                session.save(profile_dir, _open_urls(context))
            if snapshot_task:
                snapshot_task.cancel()
            await control_runner.cleanup()

            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

            return 0

    except asyncio.CancelledError:
        _safe_print("LAUNCH_CANCELLED")
        return 1
    except Exception as e:
        _safe_print(f"LAUNCH_FAILED: {type(e).__name__}: {_compact_error(e, 220)}")
        return 1
    finally:
        # The node launch server owns the browser: stopping it is what closes
        # the browser and flushes the profile once the last page is gone.
        if novnc_handles is not None:
            novnc.stop(novnc_handles)
        if ws_server is not None:
            with contextlib.suppress(Exception):
                await ws_server.stop()
        if display:
            display.kill()
            xvfb.clear()


async def run_browser(
    profile_name: str,
    proxy_str: str,
    os_type: str,
    timezone: str = "",
    locale: str = "",
) -> int:
    profile = load_profile(profile_name)
    if profile.novnc and HEADLESS is True:
        # Headless Firefox has no X display for x11vnc to attach to; only the
        # virtual display (Xvfb) can be watched.
        _safe_print("LAUNCH_FAILED: novnc requires HEADLESS=virtual")
        return 1
    if config.WS_MODE:
        return await run_ws(profile_name, proxy_str, os_type, timezone, locale)

    profile_dir = os.path.join(os.getcwd(), DATA_DIR, profile_name)

    _safe_print(f"Starting browser for {profile_name}...")

    # Camoufox's own headless="virtual" starts Xvfb before it builds the launch
    # options and stops it only when the browser closes, so every failed launch
    # left an Xvfb behind. Own the display here and stop it however we exit; the
    # record lets the launcher stop it if this process is killed instead.
    display = None
    novnc_handles: NovncHandles | None = None
    try:
        # Inside the try like run_ws: a missing captcha addon must report
        # LAUNCH_FAILED rather than escape as a traceback.
        fingerprint_data = load_or_create(profile_dir, os_type)
        launch_config = {
            "headless": HEADLESS,
            "os": os_type,
            "fingerprint": fingerprint_data,
            "humanize": True,
            "block_images": False,
            "user_data_dir": profile_dir,
            "persistent_context": True,
            # Only a launch that carries the captcha addon can solve CAPTCHAs;
            # both are no-ops while the profile's switch is off.
            "addons": addons_for(profile),
            # 恒开主世界：内置挑战求解器（ALTCHA/Friendly/CAP/Turnstile）用 ``mw:``
            # 前缀读页面里的 JS 对象，而 Camoufox 只在 ``main_world_eval`` 为真时才允许
            # 主世界脚本。它只是「允许」：没加前缀的 evaluate 仍走隔离世界，所以公开的
            # evaluate 动作行为不变；此前绑在 captcha 开关上，导致不开插件就解不了挑战。
            "main_world_eval": True,
            **geo_overrides(timezone, locale),
        }

        proxy_config = parse_proxy(proxy_str)
        if proxy_config:
            launch_config["proxy"] = proxy_config

        # Blocking (up to ~30 s over a slow proxy), so off the event loop; inside
        # the try so a dead proxy reports LAUNCH_FAILED like any launch error.
        ip = await asyncio.to_thread(exit_ip, proxy_str)
        launch_config["geoip"] = ip
        if not locale:
            launch_config["locale"] = await asyncio.to_thread(stable_locale, profile_dir, ip)
        pin_geoip_locale(launch_config["locale"])
        if HEADLESS == "virtual":
            await asyncio.to_thread(xvfb.sweep_stale)
            # 与 run_ws 一致：noVNC 的 Xvfb 屏按指纹的设备像素推导。
            if profile.novnc:
                screen = novnc_screen(fingerprint_data)
                display = VirtualDisplay(screen=screen)
            else:
                screen = None
                display = VirtualDisplay()
            launch_config["headless"] = False
            launch_config["virtual_display"] = display.get()
            if profile.novnc:
                novnc_handles = novnc.spawn(launch_config["virtual_display"], screen)
                _safe_print(f"NOVNC:{novnc_handles.web_port}:{novnc_handles.token}")
                xvfb.record(
                    display.proc.pid,
                    launch_config["virtual_display"],
                    extra_pids=novnc_handles.pids,
                )
            else:
                xvfb.record(display.proc.pid, launch_config["virtual_display"])
        launch_config = _apply_click_stealth(launch_config, profile)
        async with AsyncCamoufox(**launch_config) as context:
            if not context.pages:
                await context.new_page()
            if RESTORE_TABS:
                restored = await restore_tabs(context, session.load(profile_dir))
                if restored:
                    _safe_print(f"Restored {restored} tab(s)")

            close_event = asyncio.Event()

            def on_page_close(_page: object) -> None:
                # The session ends when the last tab closes, not the first one.
                if not [p for p in context.pages if not p.is_closed()]:
                    close_event.set()

            def watch(page: object) -> None:
                page.on("close", on_page_close)

            for page in context.pages:
                watch(page)
            context.on("page", watch)
            context.on("close", lambda: close_event.set())

            control_runner, port, token = await control.serve(
                context,
                captcha=profile.captcha,
                click_stealth=profile.click_stealth,
            )
            # CONTROL must precede BROWSER_STARTED: the launcher reports the
            # profile ready on BROWSER_STARTED and callers may control it at once.
            _safe_print(f"CONTROL:{port}:{token}")
            _safe_print("BROWSER_STARTED")

            snapshot_task = (
                asyncio.create_task(snapshot_tabs(context, profile_dir, close_event))
                if RESTORE_TABS
                else None
            )
            close_task = asyncio.create_task(close_event.wait())
            shutdown_task = asyncio.create_task(_shutdown.wait())

            done, pending = await asyncio.wait(
                [close_task, shutdown_task],
                return_when=asyncio.FIRST_COMPLETED,
            )

            if close_task in done:
                _safe_print("BROWSER_CLOSED")
            elif RESTORE_TABS:
                # Graceful shutdown (signal): the tabs are still open, save them.
                session.save(profile_dir, _open_urls(context))
            if snapshot_task:
                snapshot_task.cancel()
            await control_runner.cleanup()

            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

            return 0

    except asyncio.CancelledError:
        _safe_print("LAUNCH_CANCELLED")
        return 1
    except Exception as e:
        _safe_print(f"LAUNCH_FAILED: {type(e).__name__}: {_compact_error(e, 220)}")
        return 1
    finally:
        if novnc_handles is not None:
            novnc.stop(novnc_handles)
        if display:
            display.kill()
            xvfb.clear()


async def _async_main() -> int:
    loop = asyncio.get_running_loop()
    _setup_signals(loop)
    return await run_browser(*sys.argv[1:6])


if __name__ == "__main__":
    _configure_stdio()

    if len(sys.argv) < 4:
        _safe_print("Usage: python runner.py <name> <proxy> <os> [timezone] [locale]")
        sys.exit(1)

    exit_code = 1
    try:
        exit_code = asyncio.run(_async_main())
    except KeyboardInterrupt:
        _safe_print("Interrupted by user")
        exit_code = 130

    sys.exit(exit_code)
