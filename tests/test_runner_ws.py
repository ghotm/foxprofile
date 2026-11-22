import asyncio
import sys
import types

import pytest

from src.models.profile import Profile
from src.services.browser import runner
from src.services.browser.runner import (
    announce_ws_url,
    humanize_browser,
    own_page_index,
    session_ended,
)


def test_own_page_is_created_when_context_empty():
    assert own_page_index([]) is None


def test_own_page_is_the_first_when_pages_exist():
    assert own_page_index([object()]) == 0


def test_session_ends_only_when_no_pages_left():
    assert session_ended(0) is True
    assert session_ended(1) is False


def test_captcha_addons_are_off_by_default():
    from src.services.browser.captcha import addons_for

    assert addons_for(Profile(name="alice")) == []


def test_humanize_attaches_the_raw_setting(monkeypatch):
    # attach() normalizes its argument itself; handing it a normalized value
    # raises ValueError. Lock the raw form so a later "fix" cannot break it.
    calls = []
    module = types.ModuleType("camoufox.humanize")
    module.attach = lambda target, setting, os: calls.append((target, setting, os))
    monkeypatch.setitem(sys.modules, "camoufox.humanize", module)

    browser = object()
    humanize_browser(browser, "windows")

    assert calls == [(browser, True, "windows")]


def test_missing_humanize_module_does_not_fail_the_launch(monkeypatch):
    # camoufox 0.5.9 (the pinned release) ships no humanize module.
    monkeypatch.setitem(sys.modules, "camoufox.humanize", None)

    humanize_browser(object(), "windows")


def test_full_ws_url_is_reported(capsys):
    # The port alone is not connectable: the endpoint may bind ::1 and its
    # path carries a uuid, so the runner forwards the whole URL.
    from urllib.parse import urlsplit

    class FakeServer:
        ws_url = "ws://[::1]:45123/0123456789abcdef"

    announce_ws_url(FakeServer())

    out = capsys.readouterr().out
    line = next(line for line in out.splitlines() if line.startswith("WSURL:"))
    reported = urlsplit(line.removeprefix("WSURL:"))
    expected = urlsplit(FakeServer.ws_url)
    assert (reported.hostname, reported.port, reported.path) == (
        expected.hostname,
        expected.port,
        expected.path,
    )
    assert reported.scheme == expected.scheme


class _FakePage:
    def __init__(self, closed: bool = False):
        self._closed = closed
        self.handlers: dict[str, object] = {}

    def is_closed(self) -> bool:
        return self._closed

    def on(self, event, callback) -> None:
        self.handlers[event] = callback


class _FakeContext:
    def __init__(self, pages: list[_FakePage]):
        self.pages = pages
        self.handlers: dict[str, object] = {}

    def on(self, event, callback) -> None:
        self.handlers[event] = callback

    async def new_page(self) -> _FakePage:
        page = _FakePage()
        self.pages.append(page)
        return page


class _FakeBrowser:
    def __init__(self, connected: bool = True, pages: list[_FakePage] | None = None):
        self._connected = connected
        self.handlers: dict[str, object] = {}
        self.contexts = [_FakeContext(pages or [])]

    def is_connected(self) -> bool:
        return self._connected

    def on(self, event, callback) -> None:
        self.handlers[event] = callback


class _FakeFirefox:
    def __init__(self, browser: _FakeBrowser):
        self._browser = browser

    async def connect(self, _url: str) -> _FakeBrowser:
        return self._browser


class _FakePlaywright:
    def __init__(self, browser: _FakeBrowser):
        self.firefox = _FakeFirefox(browser)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeControlRunner:
    async def cleanup(self) -> None:
        return None


class _FakeWsServer:
    ws_url = "ws://127.0.0.1:9999/abc"
    port = 9999

    def __init__(self):
        self.stopped = False

    async def stop(self) -> None:
        self.stopped = True


class _FakeDisplay:
    def __init__(self, *_args, **_kwargs):
        self.proc = types.SimpleNamespace(pid=4242)
        self.killed = False

    def get(self) -> str:
        return ":99"

    def kill(self) -> None:
        self.killed = True


def _patch_run_ws(monkeypatch, browser: _FakeBrowser):
    monkeypatch.setattr(runner, "load_profile", lambda name: Profile(name=name))
    monkeypatch.setattr(runner, "exit_ip", lambda _proxy: "203.0.113.7")
    monkeypatch.setattr(runner.xvfb, "sweep_stale", lambda: None)
    monkeypatch.setattr(runner.xvfb, "record", lambda *_a, **_k: None)
    monkeypatch.setattr(runner.xvfb, "clear", lambda: None)
    monkeypatch.setattr(runner, "VirtualDisplay", _FakeDisplay)
    monkeypatch.setattr(runner, "launch_options", lambda **_kwargs: {})
    monkeypatch.setattr(runner, "build_server_options", lambda *_a, **_k: {})
    monkeypatch.setattr(runner, "load_or_create", lambda *_a, **_k: {})
    monkeypatch.setattr(runner, "addons_for", lambda _profile: [])
    monkeypatch.setattr(runner, "stable_locale", lambda *_a, **_k: "en-US")
    monkeypatch.setattr(runner, "pin_geoip_locale", lambda _locale: None)
    monkeypatch.setattr(runner, "parse_proxy", lambda _proxy: None)
    monkeypatch.setattr(runner, "humanize_browser", lambda *_a, **_k: None)
    monkeypatch.setattr(runner.session, "load", lambda *_a, **_k: [])
    monkeypatch.setattr(runner.session, "save", lambda *_a, **_k: True)
    monkeypatch.setattr(runner, "async_playwright", lambda: _FakePlaywright(browser))
    server = _FakeWsServer()

    async def fake_spawn(*_args, **_kwargs):
        return server

    monkeypatch.setattr(runner, "spawn_server", fake_spawn)
    return server


def test_ws_url_is_published_after_hooks_and_control(monkeypatch, capsys):
    # The launcher registers the URL in the gatekeeper the moment it appears,
    # so external clients can connect and close the last page right away. The
    # close listeners and the control server must exist by then, and the URL
    # must still precede BROWSER_STARTED (the readiness signal).
    page = _FakePage()
    browser = _FakeBrowser(pages=[page])

    async def fake_serve(context, initial_page=None, captcha=False, click_stealth=False):
        # Ends the session once the runner is listening, so the wait returns.
        asyncio.get_running_loop().call_soon(context.handlers["close"])
        return _FakeControlRunner(), 4321, "tok"

    monkeypatch.setattr(runner.control, "serve", fake_serve)
    server = _patch_run_ws(monkeypatch, browser)

    assert asyncio.run(asyncio.wait_for(runner.run_ws("p", "", "windows"), timeout=5)) == 0
    assert server.stopped is True

    labels = [line.split(":", 1)[0] for line in capsys.readouterr().out.splitlines()]
    assert labels.index("CONTROL") < labels.index("WSURL") < labels.index("BROWSER_STARTED")
    assert "CONTROL" in labels and "BROWSER_CLOSED" in labels


@pytest.mark.parametrize(
    "browser",
    [
        pytest.param(_FakeBrowser(connected=False, pages=[_FakePage()]), id="disconnected"),
        pytest.param(_FakeBrowser(connected=True, pages=[_FakePage(closed=True)]), id="no-pages"),
    ],
)
def test_an_already_ended_session_reports_closed_without_waiting(monkeypatch, capsys, browser):
    # The close happened before the listeners were attached, so its event would
    # never fire: entering asyncio.wait here would hang the runner forever.
    def no_control(*_args, **_kwargs):
        raise AssertionError("control must not start for a session that already ended")

    monkeypatch.setattr(runner.control, "serve", no_control)
    server = _patch_run_ws(monkeypatch, browser)

    rc = asyncio.run(asyncio.wait_for(runner.run_ws("p", "", "windows"), timeout=5))
    assert rc == 0
    assert server.stopped is True

    labels = [line.split(":", 1)[0] for line in capsys.readouterr().out.splitlines()]
    assert "BROWSER_CLOSED" in labels
    assert "CONTROL" not in labels
    assert "WSURL" not in labels
    assert "BROWSER_STARTED" not in labels


def _novnc_handles():
    return types.SimpleNamespace(web_port=6081, token="tok", pids=[])


def _patch_novnc(monkeypatch):
    monkeypatch.setattr(runner.novnc, "spawn", lambda *_a, **_k: _novnc_handles())
    monkeypatch.setattr(runner.novnc, "stop", lambda _handles: None)


def _end_session_once_listening(monkeypatch):
    async def fake_serve(context, initial_page=None, captcha=False, click_stealth=False):
        asyncio.get_running_loop().call_soon(context.handlers["close"])
        return _FakeControlRunner(), 4321, "tok"

    monkeypatch.setattr(runner.control, "serve", fake_serve)


def test_novnc_screen_prefers_an_explicit_environment_value(monkeypatch):
    fp = {"screen": {"width": 1536, "height": 864}, "window": {"devicePixelRatio": 1.25}}

    monkeypatch.delenv("FOXPROFILE_NOVNC_RESOLUTION", raising=False)
    assert runner.novnc_screen(fp) == "1920x1080x24"
    # 推导不出来时回退到配置默认值。
    assert runner.novnc_screen(None) == runner.NOVNC_RESOLUTION

    # 显式环境变量是用户意图，必须压过指纹推导。
    monkeypatch.setenv("FOXPROFILE_NOVNC_RESOLUTION", "1600x900x24")
    assert runner.novnc_screen(fp) == "1600x900x24"


def test_ws_display_screen_comes_from_the_fingerprint(monkeypatch, capsys, tmp_path):
    screens = []

    def fake_display(*_args, **kwargs):
        screens.append(kwargs)
        return _FakeDisplay()

    monkeypatch.chdir(tmp_path)
    browser = _FakeBrowser(pages=[_FakePage()])
    _end_session_once_listening(monkeypatch)
    _patch_run_ws(monkeypatch, browser)
    _patch_novnc(monkeypatch)
    monkeypatch.setattr(runner, "VirtualDisplay", fake_display)
    monkeypatch.setattr(
        runner,
        "load_profile",
        lambda name: Profile(name=name, novnc=True),
    )
    monkeypatch.setattr(
        runner,
        "load_or_create",
        lambda *_a, **_k: {
            "screen": {"width": 1536, "height": 864},
            "window": {"devicePixelRatio": 1.25},
        },
    )
    monkeypatch.delenv("FOXPROFILE_NOVNC_RESOLUTION", raising=False)

    assert asyncio.run(asyncio.wait_for(runner.run_ws("p", "", "windows"), timeout=5)) == 0

    assert screens == [{"screen": "1920x1080x24"}]


def test_ws_display_keeps_the_default_when_novnc_is_off(monkeypatch, capsys, tmp_path):
    screens = []

    def fake_display(*_args, **kwargs):
        screens.append(kwargs)
        return _FakeDisplay()

    monkeypatch.chdir(tmp_path)
    browser = _FakeBrowser(pages=[_FakePage()])
    _end_session_once_listening(monkeypatch)
    _patch_run_ws(monkeypatch, browser)
    monkeypatch.setattr(runner, "VirtualDisplay", fake_display)
    monkeypatch.setattr(
        runner,
        "load_or_create",
        lambda *_a, **_k: {
            "screen": {"width": 1536, "height": 864},
            "window": {"devicePixelRatio": 1.25},
        },
    )

    assert asyncio.run(asyncio.wait_for(runner.run_ws("p", "", "windows"), timeout=5)) == 0

    # 不看 noVNC 时维持 Camoufox 的默认虚拟屏。
    assert screens == [{}]


def test_browser_path_sizes_the_novnc_display_from_the_fingerprint(monkeypatch, tmp_path):
    screens = []

    class _Display(_FakeDisplay):
        def __init__(self, *_args, **kwargs):
            super().__init__()
            screens.append(kwargs)

    def stop(**_kwargs):
        raise RuntimeError("stop after the launch options")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(runner, "load_profile", lambda name: Profile(name=name, novnc=True))
    monkeypatch.setattr(runner, "HEADLESS", "virtual")
    monkeypatch.setattr(runner.config, "WS_MODE", False)
    monkeypatch.setattr(runner, "VirtualDisplay", _Display)
    monkeypatch.setattr(runner, "AsyncCamoufox", stop)
    monkeypatch.setattr(runner, "exit_ip", lambda _proxy: "203.0.113.7")
    monkeypatch.setattr(runner, "stable_locale", lambda *_a, **_k: "en-US")
    monkeypatch.setattr(runner, "pin_geoip_locale", lambda _locale: None)
    monkeypatch.setattr(runner, "addons_for", lambda _profile: [])
    monkeypatch.setattr(runner, "parse_proxy", lambda _proxy: None)
    monkeypatch.setattr(
        runner,
        "load_or_create",
        lambda *_a, **_k: {
            "screen": {"width": 1536, "height": 864},
            "window": {"devicePixelRatio": 1.25},
        },
    )
    monkeypatch.setattr(runner.xvfb, "sweep_stale", lambda: None)
    monkeypatch.setattr(runner.xvfb, "record", lambda *_a, **_k: None)
    monkeypatch.setattr(runner.xvfb, "clear", lambda: None)
    _patch_novnc(monkeypatch)
    monkeypatch.delenv("FOXPROFILE_NOVNC_RESOLUTION", raising=False)

    assert asyncio.run(runner.run_browser("p", "None", "windows")) == 1

    assert screens == [{"screen": "1920x1080x24"}]


def test_watch_session_installs_hooks_even_when_the_browser_is_gone():
    event = asyncio.Event()
    browser = _FakeBrowser(connected=False, pages=[_FakePage()])
    context = browser.contexts[0]

    assert runner.watch_session(browser, context, event) is False
    # A late close still reaches the runner instead of being lost.
    assert "disconnected" in browser.handlers
    assert "close" in context.handlers
    assert context.pages[0].handlers.get("close") is not None
