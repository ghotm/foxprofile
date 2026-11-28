"""Captcha detect / solve: the library bridge, the control actions and the routes.

All tests use fakes — no browser, no network, no real solving.
"""

import asyncio
import sys
import types

import pytest
from fastapi.testclient import TestClient

from src.services.browser import captcha as captcha_mod
from src.services.browser.captcha import (
    SUPPORTED,
    CaptchaConfigError,
    UnsupportedCaptcha,
    detect,
    solve,
)
from src.services.browser.control import ControlError, PageController


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# The library bridge (captcha.py)
# ---------------------------------------------------------------------------


def test_unsupported_kind_raises():
    with pytest.raises(UnsupportedCaptcha):
        run(solve(page=None, kind="hcaptcha", api_key=""))


def test_supported_declares_the_five_kinds():
    assert set(SUPPORTED) == {
        "turnstile",
        "interstitial",
        "recaptcha_v2",
        "recaptcha_v3",
        "cutcaptcha",
    }


def test_click_kinds_do_not_need_an_api_key():
    click = [kind for kind, (needs, _) in SUPPORTED.items() if not needs]
    assert set(click) == {"turnstile", "interstitial"}


def test_api_kinds_need_the_api_key():
    api = [kind for kind, (needs, _) in SUPPORTED.items() if needs]
    assert set(api) == {"recaptcha_v2", "recaptcha_v3", "cutcaptcha"}


def test_empty_api_key_for_an_api_kind_is_a_config_error():
    with pytest.raises(CaptchaConfigError, match="TWOCAPTCHA_API_KEY is not set"):
        run(solve(page=None, kind="recaptcha_v2", api_key=""))


def test_old_library_without_cutcaptcha_raises_unsupported(monkeypatch):
    # PyPI 0.1.5 has no CUTCAPTCHA member. A bare KeyError would surface as a
    # 422 with an exception class name; the caller should get a readable error.
    from enum import Enum

    import playwright_captcha.types as types_mod

    class OldCaptchaType(Enum):
        CLOUDFLARE_TURNSTILE = "cloudflare_turnstile"
        CLOUDFLARE_INTERSTITIAL = "cloudflare_interstitial"
        RECAPTCHA_V2 = "recaptcha_v2"
        RECAPTCHA_V3 = "recaptcha_v3"

    monkeypatch.setattr(types_mod, "CaptchaType", OldCaptchaType)

    with pytest.raises(
        UnsupportedCaptcha, match="not supported by the installed playwright-captcha"
    ):
        captcha_mod._captcha_type("cutcaptcha")


# ---------------------------------------------------------------------------
# The addon directory
# ---------------------------------------------------------------------------


def _fake_addon_module(monkeypatch, path):
    """Stand in for the library's addon-path module, whatever it exports."""
    name = "playwright_captcha.utils.camoufox_add_init_script.add_init_script"
    module = types.ModuleType(name)
    module.get_addon_path = lambda: str(path)
    monkeypatch.setitem(sys.modules, name, module)
    return path


def _fake_addon(monkeypatch, tmp_path):
    addon = tmp_path / "addon"
    addon.mkdir()
    (addon / "manifest.json").write_text("{}")
    return _fake_addon_module(monkeypatch, addon)


def test_addons_for_returns_the_addon_directory(monkeypatch, tmp_path):
    from src.models.profile import Profile
    from src.services.browser.captcha import addons_for

    addon = _fake_addon(monkeypatch, tmp_path)

    assert addons_for(Profile(name="p", captcha=True)) == [str(addon)]


def test_addons_for_reports_a_missing_addon(monkeypatch, tmp_path):
    from src.models.profile import Profile
    from src.services.browser.captcha import addons_for

    missing = _fake_addon_module(monkeypatch, tmp_path / "gone")

    with pytest.raises(CaptchaConfigError, match=f"playwright-captcha addon not found: {missing}"):
        addons_for(Profile(name="p", captcha=True))


def test_addons_for_ignores_the_addon_when_the_switch_is_off(monkeypatch):
    from src.models.profile import Profile
    from src.services.browser.captcha import addons_for

    def explode():
        raise AssertionError("the addon must not be looked up while the switch is off")

    module = types.ModuleType("playwright_captcha.utils.camoufox_add_init_script.add_init_script")
    module.get_addon_path = explode
    monkeypatch.setitem(
        sys.modules,
        "playwright_captcha.utils.camoufox_add_init_script.add_init_script",
        module,
    )

    assert addons_for(Profile(name="p")) == []


def test_addons_for_reports_a_non_writable_addon(monkeypatch, tmp_path):
    # The solver writes <addon>/scripts/ at prepare(); a root-owned install in
    # a container would otherwise fail every detect/solve with a 422 pointing
    # inside site-packages. The launch must name the real cause.
    from src.models.profile import Profile
    from src.services.browser.captcha import addons_for

    _fake_addon(monkeypatch, tmp_path)
    monkeypatch.setattr(captcha_mod.os, "access", lambda *_args: False)

    with pytest.raises(CaptchaConfigError, match="not writable"):
        addons_for(Profile(name="p", captcha=True))


class _RecordingSolver:
    """Stands in for ClickSolver / TwoCaptchaSolver; records every call."""

    calls: list[tuple] = []
    data: dict = {}
    raise_on_present = False

    def __init__(self, framework=None, page=None, **kwargs):
        type(self).calls.append(("init", framework, kwargs))
        self.page = page

    async def prepare(self):
        type(self).calls.append(("prepare", self.page))

    async def cleanup(self):
        type(self).calls.append(("cleanup", self.page))

    async def detect_captcha_data(self, captcha_container=None, captcha_type=None):
        from playwright_captcha.utils.exceptions import CaptchaDataDetectionError

        type(self).calls.append(("detect", captcha_type))
        if captcha_type is None or captcha_type.name == "CLOUDFLARE_INTERSTITIAL":
            if type(self).raise_on_present:
                raise CaptchaDataDetectionError("interstitial data never arrived")
            return {}
        return type(self).data.get(captcha_type, {})

    async def solve_captcha(self, captcha_container=None, captcha_type=None, **kwargs):
        type(self).calls.append(("solve", captcha_type))
        return True


def _patch_solvers(monkeypatch):
    import playwright_captcha as pw

    _RecordingSolver.calls = []
    monkeypatch.setattr(pw, "ClickSolver", _RecordingSolver)
    monkeypatch.setattr(pw, "TwoCaptchaSolver", _RecordingSolver)
    return pw


class _Locator:
    def __init__(self, count):
        self._count = count

    async def count(self):
        return self._count


class FakeDomPage:
    """A page that only answers the Cloudflare-marker locators turnstile needs."""

    html = ""

    def __init__(self, markers=()):
        self.markers = set(markers)

    def locator(self, selector):
        return _Locator(1 if selector in self.markers else 0)

    async def content(self):
        return self.html


class FakeContentPage(FakeDomPage):
    """A FakeDomPage whose content() returns the HTML the fallback classifier sees."""

    def __init__(self, html="", markers=()):
        super().__init__(markers)
        self.html = html


def test_detect_returns_none_without_a_captcha(monkeypatch):
    from playwright_captcha.types import CaptchaType

    _patch_solvers(monkeypatch)
    _RecordingSolver.data = {}
    _RecordingSolver.raise_on_present = True  # interstitial raises once nothing was seen

    assert run(detect(FakeDomPage())) is None
    probed = [call[1] for call in _RecordingSolver.calls if call[0] == "detect"]
    assert probed == [
        CaptchaType.CUTCAPTCHA,
        CaptchaType.CLOUDFLARE_TURNSTILE,
        CaptchaType.RECAPTCHA_V2,
        CaptchaType.RECAPTCHA_V3,
        CaptchaType.CLOUDFLARE_INTERSTITIAL,  # last: it blocks until its timeout
    ]


def test_detect_reports_the_kind(monkeypatch):
    from playwright_captcha.types import CaptchaType

    _patch_solvers(monkeypatch)
    _RecordingSolver.data = {CaptchaType.CLOUDFLARE_TURNSTILE: {"site_key": "k"}}
    _RecordingSolver.raise_on_present = True

    page = FakeDomPage({'iframe[src*="challenges.cloudflare.com"]'})

    assert run(detect(page)) == "turnstile"


def test_detect_reports_the_first_probe_that_finds_data(monkeypatch):
    from playwright_captcha.types import CaptchaType

    _patch_solvers(monkeypatch)
    _RecordingSolver.data = {
        CaptchaType.RECAPTCHA_V2: {"site_key": "k2"},
        CaptchaType.RECAPTCHA_V3: {"site_key": "k3"},
    }
    _RecordingSolver.raise_on_present = True

    assert run(detect(FakeDomPage())) == "recaptcha_v2"


def test_detect_prefers_cutcaptcha_over_the_generic_widget_detectors(monkeypatch):
    # A CutCaptcha widget also satisfies the [data-sitekey] probes of
    # turnstile and reCAPTCHA v2; only its own selector is specific.
    from playwright_captcha.types import CaptchaType

    _patch_solvers(monkeypatch)
    _RecordingSolver.data = {
        CaptchaType.CUTCAPTCHA: {"site_key": "cut"},
        CaptchaType.CLOUDFLARE_TURNSTILE: {"site_key": "cut"},
        CaptchaType.RECAPTCHA_V2: {"site_key": "cut"},
    }
    _RecordingSolver.raise_on_present = True

    assert run(detect(FakeDomPage())) == "cutcaptcha"


def test_detect_reports_recaptcha_v2_when_turnstile_also_matches(monkeypatch):
    # v2's widget carries data-sitekey, so the turnstile detector matches it
    # too. Without Cloudflare markup the page must not be reported as turnstile.
    from playwright_captcha.types import CaptchaType

    _patch_solvers(monkeypatch)
    _RecordingSolver.data = {
        CaptchaType.CLOUDFLARE_TURNSTILE: {"site_key": "v2"},
        CaptchaType.RECAPTCHA_V2: {"site_key": "v2"},
    }
    _RecordingSolver.raise_on_present = True

    assert run(detect(FakeDomPage())) == "recaptcha_v2"


def test_detect_does_not_call_a_widget_turnstile_without_cloudflare_markup(monkeypatch):
    from playwright_captcha.types import CaptchaType

    _patch_solvers(monkeypatch)
    _RecordingSolver.data = {
        CaptchaType.CLOUDFLARE_TURNSTILE: {"site_key": "https://example.com/key"}
    }
    _RecordingSolver.raise_on_present = True

    assert run(detect(FakeDomPage())) is None


def test_detect_accepts_each_cloudflare_marker(monkeypatch):
    from playwright_captcha.types import CaptchaType

    for marker in (".cf-turnstile", "#cf-turnstile"):
        _patch_solvers(monkeypatch)
        _RecordingSolver.data = {CaptchaType.CLOUDFLARE_TURNSTILE: {"site_key": "k"}}
        _RecordingSolver.raise_on_present = True

        assert run(detect(FakeDomPage({marker}))) == "turnstile"


class _StrictModeSolver(_RecordingSolver):
    """All detectors report nothing; turnstile hits Playwright's strict mode."""

    async def detect_captcha_data(self, captcha_container=None, captcha_type=None):
        from playwright_captcha.utils.exceptions import CaptchaDataDetectionError

        type(self).calls.append(("detect", captcha_type))
        if captcha_type is None or captcha_type.name == "CLOUDFLARE_INTERSTITIAL":
            raise CaptchaDataDetectionError("interstitial data never arrived")
        if captcha_type.name == "CLOUDFLARE_TURNSTILE":
            # 库内部对 [data-sitekey] 直接 get_attribute；多元素页面抛的是普通
            # Error，不是它自己的 CaptchaDataDetectionError。
            raise Exception(
                'strict mode violation: locator("[data-sitekey]") resolved to 3 elements'
            )
        return {}


def _patch_strict_mode_solver(monkeypatch):
    import playwright_captcha as pw

    _RecordingSolver.calls = []
    monkeypatch.setattr(pw, "ClickSolver", _StrictModeSolver)
    monkeypatch.setattr(pw, "TwoCaptchaSolver", _RecordingSolver)
    return pw


_NO_CHALLENGE_HTML = "<html><body><p>Nothing to solve here.</p></body></html>"


def test_detect_survives_a_strict_mode_violation(monkeypatch):
    from playwright_captcha.types import CaptchaType

    _patch_strict_mode_solver(monkeypatch)
    page = FakeContentPage(html=_NO_CHALLENGE_HTML)

    assert run(detect(page)) is None
    # 一个检测器抛普通异常后，其余 kind 仍要被探测到。
    probed = [call[1] for call in _RecordingSolver.calls if call[0] == "detect"]
    assert probed == [
        CaptchaType.CUTCAPTCHA,
        CaptchaType.CLOUDFLARE_TURNSTILE,
        CaptchaType.RECAPTCHA_V2,
        CaptchaType.RECAPTCHA_V3,
        CaptchaType.CLOUDFLARE_INTERSTITIAL,
    ]


def test_detect_falls_back_to_the_builtin_classifier_for_turnstile(monkeypatch):
    from tests.challenge.fixtures.cloudflare import CF_TURNSTILE_MARKUP

    _patch_strict_mode_solver(monkeypatch)
    page = FakeContentPage(html=CF_TURNSTILE_MARKUP[0])

    assert run(detect(page)) == "turnstile"


def test_detect_fallback_covers_the_interstitial(monkeypatch):
    from tests.challenge.fixtures.cloudflare import CF_TITLE_INTERSTITIAL

    _patch_strict_mode_solver(monkeypatch)
    page = FakeContentPage(html=CF_TITLE_INTERSTITIAL)

    assert run(detect(page)) == "interstitial"


def test_detect_fallback_never_guesses_recaptcha(monkeypatch):
    from tests.challenge.fixtures.recaptcha import RECAPTCHA_V2_SHELL

    _patch_strict_mode_solver(monkeypatch)
    page = FakeContentPage(html=RECAPTCHA_V2_SHELL)

    # 检测层只能给出 "recaptcha"，分不清 v2/v3；猜错会让 solve 用错 solver。
    assert run(detect(page)) is None


def test_solve_click_kind_probes_without_the_key(monkeypatch):
    from playwright_captcha.types import CaptchaType

    pw = _patch_solvers(monkeypatch)
    page = object()

    solved = run(solve(page=page, kind="turnstile", api_key=""))

    assert solved is True
    assert [call[0] for call in _RecordingSolver.calls] == ["init", "prepare", "solve", "cleanup"]
    assert _RecordingSolver.calls[0][1] is pw.FrameworkType.CAMOUFOX
    assert _RecordingSolver.calls[2][1] is CaptchaType.CLOUDFLARE_TURNSTILE


def test_solve_api_kind_passes_the_key_to_the_client(monkeypatch):
    from playwright_captcha.types import CaptchaType

    seen = {}

    class Client:
        def __init__(self, api_key):
            seen["key"] = api_key

    _patch_solvers(monkeypatch)
    monkeypatch.setitem(sys.modules, "twocaptcha", types.SimpleNamespace(AsyncTwoCaptcha=Client))

    solved = run(solve(page=object(), kind="cutcaptcha", api_key="secret"))

    assert solved is True
    assert seen["key"] == "secret"
    assert _RecordingSolver.calls[2][1] is CaptchaType.CUTCAPTCHA
    assert _RecordingSolver.calls[0][2]["async_two_captcha_client"] is not None


def test_solve_treats_already_solved_as_success(monkeypatch):
    from playwright_captcha.utils.exceptions import CaptchaAlreadySolvedException

    class AlreadySolved(_RecordingSolver):
        async def solve_captcha(self, captcha_container=None, captcha_type=None, **kwargs):
            raise CaptchaAlreadySolvedException("challenge was bypassed")

    pw = pytest.importorskip("playwright_captcha")
    monkeypatch.setattr(pw, "ClickSolver", AlreadySolved)

    assert run(solve(page=object(), kind="interstitial", api_key="")) is True


# ---------------------------------------------------------------------------
# The control layer
# ---------------------------------------------------------------------------


class FakePage:
    def __init__(self, url="about:blank"):
        self.url = url
        self.closed = False
        self.detect_result: str | None = None
        self.solve_calls: list[tuple] = []

    def is_closed(self):
        return self.closed

    async def title(self):
        return "T"


class FakeContext:
    def __init__(self, page=None):
        self.pages = [page] if page else []

    async def new_page(self):
        page = FakePage()
        self.pages.append(page)
        return page


def _controller(monkeypatch, page=None, enabled=True):
    async def fake_detect(p):
        return p.detect_result

    async def fake_solve(p, kind, api_key):
        if kind not in SUPPORTED:
            raise UnsupportedCaptcha(f"Unsupported captcha kind: {kind}")
        p.solve_calls.append((kind, api_key))
        return True

    monkeypatch.setattr(captcha_mod, "detect", fake_detect)
    monkeypatch.setattr(captcha_mod, "solve", fake_solve)
    return PageController(FakeContext(page), captcha=enabled)


def test_control_detect_forwards_to_the_bridge(monkeypatch):
    page = FakePage(url="https://x/")
    page.detect_result = "turnstile"
    c = _controller(monkeypatch, page)

    assert run(c.detect_captcha()) == {"type": "turnstile"}


def test_control_solve_forwards_to_the_bridge_with_the_configured_key(monkeypatch):
    from src.services.browser import control as control_mod

    monkeypatch.setattr(control_mod.config, "TWOCAPTCHA_API_KEY", "from-config")
    page = FakePage(url="https://x/")
    c = _controller(monkeypatch, page)

    assert run(c.solve_captcha(kind="recaptcha_v3")) == {"solved": True, "type": "recaptcha_v3"}
    assert page.solve_calls == [("recaptcha_v3", "from-config")]


def test_control_solve_rejects_an_unknown_kind(monkeypatch):
    c = _controller(monkeypatch, FakePage())

    with pytest.raises(ControlError, match="Unsupported captcha kind"):
        run(c.solve_captcha(kind="hcaptcha"))


def test_control_maps_a_missing_library_kind_to_a_control_error(monkeypatch):
    c = _controller(monkeypatch, FakePage())

    async def solve_without_cutcaptcha(p, kind, api_key):
        raise UnsupportedCaptcha(
            f"captcha kind '{kind}' is not supported by the installed playwright-captcha version"
        )

    monkeypatch.setattr(captcha_mod, "solve", solve_without_cutcaptcha)

    with pytest.raises(ControlError, match="not supported by the installed playwright-captcha"):
        run(c.solve_captcha(kind="cutcaptcha"))


def test_control_actions_require_the_profile_switch():
    c = PageController(FakeContext(FakePage()), captcha=False)

    with pytest.raises(ControlError, match="captcha is not enabled for this profile"):
        run(c.dispatch("detect_captcha", {}))
    with pytest.raises(ControlError, match="captcha is not enabled for this profile"):
        run(c.dispatch("solve_captcha", {"kind": "turnstile"}))


def test_new_actions_are_dispatchable():
    assert {"detect_captcha", "solve_captcha"} <= set(PageController.ACTIONS)


def test_serve_and_controller_accept_the_switch():
    import inspect

    from src.services.browser import control

    assert "captcha" in inspect.signature(control.serve).parameters
    default = inspect.signature(control.PageController.__init__).parameters["captcha"].default
    assert default is False


# ---------------------------------------------------------------------------
# The runner: the desktop (non-WS) launch must carry the switch too
# ---------------------------------------------------------------------------


def _desktop_launch_kwargs(monkeypatch, tmp_path, captcha_on: bool) -> dict:
    """Run the desktop path up to AsyncCamoufox and capture its kwargs."""
    from src.models.profile import Profile
    from src.services.browser import runner

    seen: dict = {}

    def camoufox(**config):
        seen.update(config)
        raise RuntimeError("stop after the launch options")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(runner, "AsyncCamoufox", camoufox)
    monkeypatch.setattr(runner, "load_or_create", lambda *_: {})
    monkeypatch.setattr(runner, "exit_ip", lambda *_: "5.6.7.8")
    monkeypatch.setattr(runner, "stable_locale", lambda *_: "en-US")
    monkeypatch.setattr(runner, "HEADLESS", False)  # never start Xvfb
    monkeypatch.setattr(runner, "load_profile", lambda name: Profile(name=name, captcha=captcha_on))

    assert asyncio.run(runner.run_browser("p", "None", "windows")) == 1
    return seen


def test_desktop_launch_config_injects_the_captcha_addon(monkeypatch, tmp_path):
    addon = _fake_addon(monkeypatch, tmp_path)

    seen = _desktop_launch_kwargs(monkeypatch, tmp_path, captcha_on=True)

    assert seen["main_world_eval"] is True
    assert seen["addons"] == [str(addon)]


def test_desktop_launch_keeps_the_main_world_without_the_captcha_switch(monkeypatch, tmp_path):
    # 内置挑战求解器（ALTCHA/Friendly/CAP/Turnstile）靠 ``mw:`` 读页面 JS 对象，
    # 而 Camoufox 只在 main_world_eval 为真时才允许主世界脚本。它与 captcha
    # 插件开关无关，所以关掉插件也必须保持开启。
    seen = _desktop_launch_kwargs(monkeypatch, tmp_path, captcha_on=False)

    assert seen["main_world_eval"] is True
    assert seen["addons"] == []


def test_desktop_launch_reports_a_missing_addon(monkeypatch, tmp_path, capsys):
    _fake_addon_module(monkeypatch, tmp_path / "gone")

    seen = _desktop_launch_kwargs(monkeypatch, tmp_path, captcha_on=True)

    assert seen == {}  # AsyncCamoufox never got called
    assert (
        "LAUNCH_FAILED: CaptchaConfigError: playwright-captcha addon not found: "
        in capsys.readouterr().out
    )


# ---------------------------------------------------------------------------
# The REST routes
# ---------------------------------------------------------------------------


class FakeLauncher:
    """Records forwarded actions; nothing is running for real."""

    def __init__(self, results=None):
        self.calls: list[tuple] = []
        self._results = results or {}

    def is_locked(self, name):
        return False

    def control(self, name, action, params=None, timeout=60):
        self.calls.append((name, action, params))
        fallback = (
            {"type": "turnstile"}
            if action == "detect_captcha"
            else {"solved": True, "type": "turnstile"}
        )
        return self._results.get(action, fallback)


class FakePM:
    profiles = {"alice": types.SimpleNamespace(name="alice", engine="camoufox")}


def _client(launcher):
    from src.api.app import create_app
    from src.core.container import Container

    container = Container()
    container._instances["bl"] = launcher
    container._instances["pm"] = FakePM()
    return TestClient(create_app(container), base_url="http://127.0.0.1")


def test_detect_captcha_route_forwards_to_control():
    launcher = FakeLauncher({"detect_captcha": {"type": None}})
    client = _client(launcher)

    response = client.post("/api/v1/browser/alice/page/detect-captcha")

    assert response.status_code == 200
    assert response.json() == {"type": None}
    assert launcher.calls == [("alice", "detect_captcha", {})]


def test_solve_captcha_route_forwards_the_kind():
    launcher = FakeLauncher({"solve_captcha": {"solved": True, "type": "recaptcha_v2"}})
    client = _client(launcher)

    response = client.post(
        "/api/v1/browser/alice/page/solve-captcha", json={"kind": "recaptcha_v2"}
    )

    assert response.status_code == 200
    assert response.json() == {"solved": True, "type": "recaptcha_v2"}
    assert launcher.calls == [("alice", "solve_captcha", {"kind": "recaptcha_v2"})]


def test_captcha_routes_need_a_known_profile():
    client = _client(FakeLauncher())

    assert client.post("/api/v1/browser/ghost/page/detect-captcha").status_code == 404
    response = client.post("/api/v1/browser/ghost/page/solve-captcha", json={"kind": "turnstile"})
    assert response.status_code == 404
