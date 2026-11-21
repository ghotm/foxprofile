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


def test_detect_returns_none_without_a_captcha(monkeypatch):
    from playwright_captcha.types import CaptchaType

    _patch_solvers(monkeypatch)
    _RecordingSolver.data = {}
    _RecordingSolver.raise_on_present = True  # interstitial raises once nothing was seen

    assert run(detect(object())) is None
    probed = [call[1] for call in _RecordingSolver.calls if call[0] == "detect"]
    assert probed == [
        CaptchaType.CLOUDFLARE_TURNSTILE,
        CaptchaType.RECAPTCHA_V2,
        CaptchaType.RECAPTCHA_V3,
        CaptchaType.CUTCAPTCHA,
        CaptchaType.CLOUDFLARE_INTERSTITIAL,  # last: it blocks until its timeout
    ]


def test_detect_reports_the_kind(monkeypatch):
    from playwright_captcha.types import CaptchaType

    _patch_solvers(monkeypatch)
    _RecordingSolver.data = {CaptchaType.CLOUDFLARE_TURNSTILE: {"site_key": "k"}}
    _RecordingSolver.raise_on_present = True

    assert run(detect(object())) == "turnstile"


def test_detect_reports_the_first_probe_that_finds_data(monkeypatch):
    from playwright_captcha.types import CaptchaType

    _patch_solvers(monkeypatch)
    _RecordingSolver.data = {
        CaptchaType.RECAPTCHA_V2: {"site_key": "k2"},
        CaptchaType.RECAPTCHA_V3: {"site_key": "k3"},
    }
    _RecordingSolver.raise_on_present = True

    assert run(detect(object())) == "recaptcha_v2"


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
# The REST routes
# ---------------------------------------------------------------------------


class FakeLauncher:
    """Records forwarded actions; nothing is running for real."""

    def __init__(self, results=None):
        self.calls: list[tuple] = []
        self._results = results or {}

    def is_locked(self, name):
        return False

    def control(self, name, action, params=None):
        self.calls.append((name, action, params))
        fallback = (
            {"type": "turnstile"}
            if action == "detect_captcha"
            else {"solved": True, "type": "turnstile"}
        )
        return self._results.get(action, fallback)


class FakePM:
    profiles = {"alice": types.SimpleNamespace(name="alice")}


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
