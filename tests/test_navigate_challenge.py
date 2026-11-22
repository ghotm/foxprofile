"""``navigate`` 的 ``handle_challenge`` 接线。

两条硬约束：
- 不传 ``handle_challenge`` 时返回值形状与调用序列逐字不变；
- 传了之后只在原结果上**新增** ``challenge`` 键，取不到响应元数据也不能报错。
"""

from __future__ import annotations

import asyncio

import pytest

from src.api.routes import page as page_routes
from src.api.schemas.page import NavigateRequest
from src.models.profile import Profile
from src.services.browser import control
from src.services.challenge import Budget, ChallengeOutcome

CLEAN_HTML = "<html><title>ok</title><body>real content</body></html>"


class FakeResponse:
    def __init__(self, status: int = 200, headers: dict[str, str] | None = None) -> None:
        self.status = status
        self._headers = headers or {}

    async def all_headers(self) -> dict[str, str]:
        return dict(self._headers)


class SlowResponse(FakeResponse):
    async def all_headers(self) -> dict[str, str]:
        await asyncio.sleep(5)
        return {}


class BrokenResponse(FakeResponse):
    async def all_headers(self) -> dict[str, str]:
        raise RuntimeError("target closed")


class FakePage:
    def __init__(self, html: str = CLEAN_HTML, response=None) -> None:
        self.url = "about:blank"
        self.closed = False
        self.html = html
        self.response = response
        self.calls: list[tuple] = []

    def is_closed(self) -> bool:
        return self.closed

    async def title(self) -> str:
        return "T"

    async def goto(self, url: str, wait_until: str = "load"):
        self.calls.append(("goto", url, wait_until))
        self.url = url
        return self.response

    async def content(self) -> str:
        self.calls.append(("content",))
        return self.html

    async def close(self) -> None:
        self.closed = True

    async def bring_to_front(self) -> None:
        pass


class ExplodingContentPage(FakePage):
    async def content(self) -> str:
        raise RuntimeError("page is navigating")


class FakeContext:
    def __init__(self, page: FakePage | None = None) -> None:
        self.pages = [page or FakePage()]

    async def new_page(self) -> FakePage:
        page = FakePage()
        self.pages.append(page)
        return page


def run(coro):
    return asyncio.run(coro)


def test_default_navigate_result_and_call_sequence_are_unchanged() -> None:
    page = FakePage(response=FakeResponse())
    controller = control.PageController(FakeContext(page))

    result = run(controller.dispatch("navigate", {"url": "example.com"}))

    assert result == {"url": "https://example.com", "title": "T"}
    assert page.calls == [("goto", "https://example.com", "load")]


def test_handle_challenge_adds_only_the_challenge_key() -> None:
    page = FakePage(response=FakeResponse())
    controller = control.PageController(FakeContext(page))

    result = run(controller.dispatch("navigate", {"url": "example.com", "handle_challenge": True}))

    assert result["url"] == "https://example.com"
    assert result["title"] == "T"
    assert result["challenge"] == {
        "type": "none",
        "resolution": "ok",
        "solved": [],
        "reason": "",
    }
    assert page.calls[0] == ("goto", "https://example.com", "load")


class Capture:
    """替换 ``route_challenge``：记录入参，不碰真实等待器。"""

    def __init__(self) -> None:
        self.kwargs: dict = {}

    async def __call__(self, page, budget, **kwargs) -> ChallengeOutcome:
        self.kwargs = {"page": page, "budget": budget, **kwargs}
        return ChallengeOutcome("none", "ok")


@pytest.fixture
def captured(monkeypatch) -> Capture:
    capture = Capture()
    monkeypatch.setattr(control.challenge_router, "route_challenge", capture)
    return capture


def test_missing_response_metadata_is_passed_as_none(captured) -> None:
    page = FakePage(response=None)
    controller = control.PageController(FakeContext(page))

    result = run(controller.dispatch("navigate", {"url": "example.com", "handle_challenge": True}))

    assert result["challenge"]["type"] == "none"
    assert captured.kwargs["status"] is None
    assert captured.kwargs["headers"] is None


def test_response_metadata_is_read_after_goto(captured) -> None:
    page = FakePage(response=FakeResponse(403, {"cf-mitigated": "challenge"}))
    controller = control.PageController(FakeContext(page))

    run(controller.dispatch("navigate", {"url": "example.com", "handle_challenge": True}))

    assert captured.kwargs["status"] == 403
    assert captured.kwargs["headers"] == {"cf-mitigated": "challenge"}
    assert captured.kwargs["url"] == "https://example.com"
    assert captured.kwargs["html"] == CLEAN_HTML


def test_slow_headers_degrade_to_none_without_failing_navigate(captured, monkeypatch) -> None:
    monkeypatch.setattr(control, "RESPONSE_META_TIMEOUT_S", 0.01)
    page = FakePage(response=SlowResponse(403, {"cf-mitigated": "challenge"}))
    controller = control.PageController(FakeContext(page))

    result = run(controller.dispatch("navigate", {"url": "example.com", "handle_challenge": True}))

    assert result["challenge"]["type"] == "none"
    assert captured.kwargs["headers"] is None


def test_broken_headers_degrade_to_none(captured) -> None:
    page = FakePage(response=BrokenResponse(403, {"cf-mitigated": "challenge"}))
    controller = control.PageController(FakeContext(page))

    result = run(controller.dispatch("navigate", {"url": "example.com", "handle_challenge": True}))

    assert result["challenge"]["type"] == "none"
    assert captured.kwargs["headers"] is None


def test_unreadable_content_degrades_to_empty(captured) -> None:
    page = ExplodingContentPage()
    controller = control.PageController(FakeContext(page))

    result = run(controller.dispatch("navigate", {"url": "example.com", "handle_challenge": True}))

    assert result["challenge"]["type"] == "none"
    assert captured.kwargs["html"] == ""


def test_challenge_budget_is_the_documented_window(captured) -> None:
    page = FakePage()
    controller = control.PageController(FakeContext(page))

    run(controller.dispatch("navigate", {"url": "example.com", "handle_challenge": True}))

    budget = captured.kwargs["budget"]
    assert isinstance(budget, Budget)
    assert control.CHALLENGE_BUDGET_MS == 45_000
    assert budget.total_ms == control.CHALLENGE_BUDGET_MS


@pytest.mark.parametrize(
    ("click_stealth", "captcha", "expected"),
    [
        (True, False, True),
        (True, True, False),
        (False, False, False),
        (False, True, False),
    ],
)
def test_click_enabled_is_profile_click_stealth_and_not_captcha(
    captured, click_stealth, captcha, expected
) -> None:
    controller = control.PageController(FakeContext(), captcha=captcha, click_stealth=click_stealth)

    run(controller.dispatch("navigate", {"url": "example.com", "handle_challenge": True}))

    assert captured.kwargs["click_enabled"] is expected


def test_schema_defaults_handle_challenge_to_false() -> None:
    assert NavigateRequest(url="example.com").handle_challenge is False
    assert NavigateRequest(url="example.com", handle_challenge=True).handle_challenge is True


def test_route_forwards_handle_challenge_to_the_controller() -> None:
    class PM:
        profiles = {"p": Profile(name="p")}

    class BL:
        launched: dict = {}

        def is_locked(self, name: str) -> bool:
            return False

        def control(self, name: str, action: str, params: dict, timeout: float = 60):
            self.launched = {
                "name": name,
                "action": action,
                "params": params,
                "timeout": timeout,
            }
            return {"url": "https://example.com", "title": "T"}

    class Tracker:
        def touch(self, name: str) -> None:
            pass

    bl = BL()
    body = NavigateRequest(url="example.com", handle_challenge=True)

    page_routes.navigate("p", body, pm=PM(), bl=bl, tracker=Tracker())

    assert bl.launched == {
        "name": "p",
        "action": "navigate",
        "params": {
            "url": "example.com",
            "wait_until": "load",
            "handle_challenge": True,
        },
        "timeout": 90,
    }


def test_route_keeps_the_default_timeout_without_handling() -> None:
    """不处理挑战时沿用 60 秒默认动作超时，不因本改动放宽所有动作。"""

    class PM:
        profiles = {"p": Profile(name="p")}

    class BL:
        timeout: float | None = None

        def is_locked(self, name: str) -> bool:
            return False

        def control(self, name: str, action: str, params: dict, timeout: float = 60):
            self.timeout = timeout
            return {"url": "https://example.com", "title": "T"}

    class Tracker:
        def touch(self, name: str) -> None:
            pass

    bl = BL()
    page_routes.navigate("p", NavigateRequest(url="example.com"), pm=PM(), bl=bl, tracker=Tracker())

    assert bl.timeout == 60
