"""``route_challenge`` 的分派契约。

这里只验证"谁来做"和"做完之后如何定案"：每种挑战类型必须交给正确的等待器
或求解器，还没接线的页面内 widget 直接报 ``captcha-required``，等待器/求解器
报 ``ok`` 之后还要用页面现状复核一次。等待器与求解器本身的行为分别由
``tests/challenge/test_waiters.py`` 与 ``test_solver_*.py`` 覆盖。
"""

from __future__ import annotations

import asyncio

import pytest

from src.services.challenge import CHALLENGE_TYPES, Budget, ChallengeOutcome
from src.services.challenge import router as challenge_router
from src.services.challenge.router import (
    DEFAULT_SOLVERS,
    DEFAULT_WAITERS,
    PAGE_CAPTCHA_TYPES,
    route_challenge,
)
from tests.challenge.fixtures import (
    akamai,
    anubis,
    aws_waf,
    datadome,
    ddos_guard,
    duckduckgo,
    imperva,
    pow,
)
from tests.challenge.fixtures import cloudflare as cf

URL = "https://example.test/page"

# 数美 spatial_select 的挂载点：检测器据此判成 "shumei"。
SHUMEI_HTML = (
    '<div class="shumei_captcha_wrapper mode-spatial_select">'
    '<img class="shumei_captcha_loaded_img_bg"></div>'
)

# GeeTest 不是 ChallengeType：检测结果是 "none"，只有这个标记能把它带进 embedded 通道。
GEETEST_HTML = '<script src="https://static.geetest.com/static/js/gt.4.1.0.js"></script>'


class FakeMouse:
    """CAP 的点击路径按坐标点 shadow DOM 里的 trigger。"""

    def __init__(self) -> None:
        self.clicks: list[tuple[float, float]] = []

    async def click(self, x: float, y: float) -> None:
        self.clicks.append((x, y))


class FakePage:
    """只提供 router 用得到的页面表面。

    ``evaluate`` 按脚本里的 ``foxprofile:challenge:<name>`` 标记返回"已经通过"
    的状态，因此四个求解器都能在 router 测试里真的跑到 ``ok``。
    """

    def __init__(self, html: str = "", url: str = URL) -> None:
        self.url = url
        self.html = html
        self.mouse = FakeMouse()
        self.scripts: list[str] = []
        self.content_calls = 0

    async def content(self) -> str:
        self.content_calls += 1
        return self.html

    async def title(self) -> str:
        return "T"

    async def evaluate(self, script: str, arg: object = None) -> object:
        self.scripts.append(script)
        if "altcha-state" in script:
            return {"present": True, "verified": True, "canVerify": True}
        if "friendly-state" in script:
            return {
                "present": True,
                "verified": True,
                "canStart": True,
                "hasLegacyControl": False,
                "puzzle": "",
            }
        if "cap-state" in script:
            return {
                "present": True,
                "widgets": [
                    {
                        "index": 0,
                        "hasToken": True,
                        "canSolve": True,
                        "hasTrigger": False,
                        "triggerDisabled": False,
                    }
                ],
            }
        if "shumei-state" in script:
            return {
                "id": "sm-root",
                "visible": True,
                "verified": True,
                "loaded": True,
                "src": "puzzle-1",
                "prompt": "点击图中最小的红色物体",
                "width": 300,
                "height": 150,
                "x": 0,
                "y": 0,
            }
        if "geetest-widget" in script:
            return {"visible": True, "initializing": False}
        if "geetest-success" in script:
            return {"verified": True}
        if "cf-turnstile-response" in script:
            return {"present": True, "value": "turnstile-token-value"}
        if "turnstile.getResponse" in script:
            return ""
        return None


class ExplodingContentPage(FakePage):
    """终态复核不该被调用时用：读内容即失败。

    ``message`` 允许用例说明自己期望的语义，避免失败信息误导排查方向。
    """

    def __init__(
        self,
        html: str = "",
        url: str = URL,
        *,
        message: str = "post-ok wall check must not run",
    ) -> None:
        super().__init__(html, url)
        self.message = message

    async def content(self) -> str:
        self.content_calls += 1
        raise AssertionError(self.message)


def run_route(
    html: str | None,
    *,
    headers: dict[str, str] | None = None,
    status: int | None = None,
    page: FakePage | None = None,
    click_enabled: bool = False,
    waiters: dict | None = None,
    solvers: dict | None = None,
    budget: Budget | None = None,
    solve_embedded: bool = True,
) -> ChallengeOutcome:
    return asyncio.run(
        route_challenge(
            page if page is not None else FakePage(html or ""),
            budget or Budget(1_000),
            url=URL,
            headers=headers,
            status=status,
            html=html,
            click_enabled=click_enabled,
            waiters=waiters,
            solvers=solvers,
            solve_embedded=solve_embedded,
        )
    )


def recording_waiters(resolution: str = "ok") -> tuple[dict, list[tuple[str, object]]]:
    """每个等待器都记录自己被调用，并返回同一个 resolution。"""
    calls: list[tuple[str, object]] = []

    def make(name: str):
        async def waiter(page, budget, *, url, headers, click):
            calls.append((name, click))
            return resolution

        return waiter

    return {name: make(name) for name in DEFAULT_WAITERS}, calls


def idle_waiters() -> tuple[dict, list[str]]:
    """任何等待器被调用都算分派错误。"""
    calls: list[str] = []

    async def waiter(page, budget, *, url, headers, click):
        calls.append("called")
        raise AssertionError("no waiter may run for this challenge type")

    return {name: waiter for name in DEFAULT_WAITERS}, calls


def recording_solvers(resolution: str = "ok") -> tuple[dict, list[tuple[str, object]]]:
    """每个求解器都记录自己被调用（以及拿到的 click），返回同一个 resolution。"""
    calls: list[tuple[str, object]] = []

    def make(name: str):
        async def solver(page, budget, *, url, headers, click):
            calls.append((name, click))
            return resolution

        return solver

    return {name: make(name) for name in DEFAULT_SOLVERS}, calls


def idle_solvers() -> tuple[dict, list[str]]:
    """任何求解器被调用都算分派错误。"""
    calls: list[str] = []

    async def solver(page, budget, *, url, headers, click):
        calls.append("called")
        raise AssertionError("no solver may run for this challenge type")

    return {name: solver for name in DEFAULT_SOLVERS}, calls


def test_every_challenge_type_is_covered() -> None:
    """16 类都必须有归宿：等待器、求解器、直报 captcha，或 none。"""
    covered = set(DEFAULT_WAITERS) | set(DEFAULT_SOLVERS) | set(PAGE_CAPTCHA_TYPES) | {"none"}
    assert covered == set(CHALLENGE_TYPES)
    # 两张表不能重叠：一个类型只能有一个执行者，否则"先查哪张表"就成了隐式契约。
    assert not set(DEFAULT_WAITERS) & set(DEFAULT_SOLVERS)
    assert not set(DEFAULT_WAITERS) & set(PAGE_CAPTCHA_TYPES)
    assert not set(DEFAULT_SOLVERS) & set(PAGE_CAPTCHA_TYPES)


def test_none_returns_immediately_without_a_waiter() -> None:
    waiters, calls = idle_waiters()
    outcome = run_route("<html><title>hi</title><body>hello</body></html>", waiters=waiters)
    assert outcome == ChallengeOutcome("none", "ok")
    assert calls == []


@pytest.mark.parametrize(
    ("challenge_type", "html", "headers", "status"),
    [
        ("imperva", imperva.IMPERVA_SENSOR_WALL, imperva.IMPERVA_HEADERS, 403),
        ("akamai", akamai.AKAMAI_INTERSTITIAL, None, 403),
        ("ddos-guard", ddos_guard.DDOS_GUARD_INTERSTITIAL, None, 403),
        ("aws-waf", aws_waf.AWS_WAF_CHALLENGE_HTML, None, 202),
        ("datadome", datadome.DATADOME_INTERSTITIAL, None, 403),
        ("anubis", anubis.ANUBIS_CHALLENGE, None, 200),
    ],
)
def test_provider_challenge_goes_to_its_own_waiter(challenge_type, html, headers, status) -> None:
    waiters, calls = recording_waiters()
    outcome = run_route(
        html,
        headers=headers,
        status=status,
        waiters=waiters,
        page=FakePage("<html><title>Owned</title><body>real content</body></html>"),
    )
    assert outcome == ChallengeOutcome(challenge_type, "ok")
    assert [name for name, _ in calls] == [challenge_type]


def test_response_headers_reach_detection() -> None:
    """``cf-mitigated`` 压过 DDoS-Guard 标记：分派必须用带 headers 的检测结果。"""
    waiters, calls = recording_waiters()
    outcome = run_route(
        ddos_guard.DDOS_GUARD_INTERSTITIAL,
        headers={"cf-mitigated": "challenge"},
        status=403,
        waiters=waiters,
        page=FakePage("<html><body>fresh</body></html>"),
    )
    assert outcome.type == "cloudflare-interstitial"
    assert [name for name, _ in calls] == ["cloudflare-interstitial"]


def test_cloudflare_gets_a_click_callback_only_when_enabled() -> None:
    waiters, calls = recording_waiters()

    enabled = run_route(
        cf.CF_TITLE_INTERSTITIAL,
        click_enabled=True,
        waiters=waiters,
        page=FakePage("<html><body>fresh</body></html>"),
    )
    assert enabled.resolution == "ok"
    click = calls[0][1]
    assert callable(click)
    # 点击链路本身是"尽力而为"：假页面上没有挑战帧，回调安静地返回 None。
    assert asyncio.run(click()) is None

    disabled = run_route(
        cf.CF_TITLE_INTERSTITIAL,
        click_enabled=False,
        waiters=waiters,
        page=FakePage("<html><body>fresh</body></html>"),
    )
    assert disabled.resolution == "ok"
    assert calls[1][1] is None


def test_click_callback_is_cloudflare_only() -> None:
    """``click_enabled`` 不会把点击链塞给别的厂商的等待器。"""
    waiters, calls = recording_waiters()
    outcome = run_route(
        akamai.AKAMAI_INTERSTITIAL,
        status=403,
        click_enabled=True,
        waiters=waiters,
        page=FakePage("<html><body>fresh</body></html>"),
    )
    assert outcome.resolution == "ok"
    assert calls[0][1] is None


@pytest.mark.parametrize(
    ("challenge_type", "html", "status", "marker"),
    [
        ("cloudflare-turnstile", cf.CF_TURNSTILE_MARKUP[0], 200, "cf-turnstile-response"),
        ("altcha", pow.ALTCHA_WIDGET_HTML, 200, "altcha-state"),
        ("friendly-captcha", pow.FRIENDLY_CAPTCHA_WIDGET_HTML, 200, "friendly-state"),
        ("cap", '<cap-widget data-cap-api-endpoint="/api/"></cap-widget>', 200, "cap-state"),
        ("shumei", SHUMEI_HTML, 200, "shumei-state"),
    ],
)
def test_page_widgets_go_to_their_solver(challenge_type, html, status, marker) -> None:
    """四类 widget 走各自的求解器：真的跑到 ok，且只碰各自的探针脚本。"""
    waiters, waiter_calls = idle_waiters()
    page = FakePage("<html><title>Owned</title><body>real content</body></html>")

    outcome = run_route(html, status=status, waiters=waiters, page=page)

    assert outcome == ChallengeOutcome(challenge_type, "ok")
    assert waiter_calls == []
    # 求解器确实执行过：对应标记的 evaluate 脚本被发到了页面上。
    assert any(marker in script for script in page.scripts), page.scripts


@pytest.mark.parametrize(
    ("challenge_type", "html", "status"),
    [
        ("hcaptcha", '<div class="h-captcha"></div>', 200),
        ("recaptcha", '<div class="g-recaptcha" data-sitekey="owned"></div>', 200),
        ("duckduckgo", duckduckgo.DUCKDUCKGO_ANOMALY_CHALLENGE, 202),
    ],
)
def test_page_widgets_without_a_solver_report_captcha_required(
    challenge_type, html, status
) -> None:
    """还没接线的 widget（hCaptcha / reCAPTCHA / DuckDuckGo）：直接报 captcha-required。"""
    waiters, waiter_calls = idle_waiters()
    solvers, solver_calls = idle_solvers()
    outcome = run_route(html, status=status, waiters=waiters, solvers=solvers)
    assert outcome == ChallengeOutcome(challenge_type, "captcha-required")
    assert waiter_calls == []
    assert solver_calls == []


@pytest.mark.parametrize(
    ("challenge_type", "html", "status"),
    [
        ("cloudflare-turnstile", cf.CF_TURNSTILE_MARKUP[0], 200),
        ("altcha", pow.ALTCHA_WIDGET_HTML, 200),
        ("friendly-captcha", pow.FRIENDLY_CAPTCHA_WIDGET_HTML, 200),
        ("cap", '<cap-widget data-cap-api-endpoint="/api/"></cap-widget>', 200),
        ("shumei", SHUMEI_HTML, 200),
    ],
)
def test_solver_captcha_required_is_not_retried(challenge_type, html, status) -> None:
    """求解器说需要人工就是定论：只调一次；页面仍有墙时保留原结论。"""
    solvers, calls = recording_solvers("captcha-required")
    outcome = run_route(
        html,
        status=status,
        solvers=solvers,
        # 页面现状仍是一堵墙：终态复核不会把结论升级成 ok。
        page=FakePage(cf.CF_CHL_OPT_SCRIPT),
    )

    assert outcome == ChallengeOutcome(challenge_type, "captcha-required")
    assert len(calls) == 1


def test_turnstile_click_is_offered_only_when_enabled() -> None:
    solvers, calls = recording_solvers()
    clean = "<html><title>Owned</title><body>real content</body></html>"

    enabled = run_route(
        cf.CF_TURNSTILE_MARKUP[0],
        status=200,
        click_enabled=True,
        solvers=solvers,
        page=FakePage(clean),
    )
    assert enabled.resolution == "ok"
    assert callable(calls[0][1])

    disabled = run_route(
        cf.CF_TURNSTILE_MARKUP[0],
        status=200,
        click_enabled=False,
        solvers=solvers,
        page=FakePage(clean),
    )
    assert disabled.resolution == "ok"
    assert calls[1][1] is None
    assert [name for name, _ in calls] == ["cloudflare-turnstile", "cloudflare-turnstile"]


def test_turnstile_click_disables_the_keyboard(monkeypatch: pytest.MonkeyPatch) -> None:
    """源 Turnstile 明确 ``allowKeyboard=false``：点击链必须照此传入。"""
    seen: dict[str, object] = {}

    async def fake_click(page, budget, *, allow_keyboard: bool = True):
        seen["allow_keyboard"] = allow_keyboard
        return None

    monkeypatch.setattr(challenge_router, "click_cloudflare", fake_click)
    solvers, calls = recording_solvers()
    run_route(
        cf.CF_TURNSTILE_MARKUP[0],
        status=200,
        click_enabled=True,
        solvers=solvers,
        page=FakePage("<html><body>fresh</body></html>"),
    )

    assert asyncio.run(calls[0][1]()) is None
    assert seen == {"allow_keyboard": False}


@pytest.mark.parametrize(
    ("challenge_type", "html", "status"),
    [
        ("cloudflare-turnstile", cf.CF_TURNSTILE_MARKUP[0], 200),
        ("altcha", pow.ALTCHA_WIDGET_HTML, 200),
        ("friendly-captcha", pow.FRIENDLY_CAPTCHA_WIDGET_HTML, 200),
        ("cap", '<cap-widget data-cap-api-endpoint="/api/"></cap-widget>', 200),
        ("shumei", SHUMEI_HTML, 200),
    ],
)
def test_solver_exception_degrades_to_captcha_required(challenge_type, html, status) -> None:
    """求解器抛错不能冒泡到 REST：记 debug、交回人工，也不做终态复核。"""

    async def exploding(page, budget, *, url, headers, click):
        raise RuntimeError("widget exploded")

    solvers = {name: exploding for name in DEFAULT_SOLVERS}
    outcome = run_route(
        html,
        status=status,
        solvers=solvers,
        page=ExplodingContentPage(html),
    )

    assert outcome == ChallengeOutcome(challenge_type, "captcha-required")


def test_solver_ok_still_behind_a_wall_is_downgraded_to_blocked() -> None:
    """求解器说通过不算数：页面现状仍有墙 → blocked（复用终态复核）。"""
    solvers, _ = recording_solvers("ok")
    outcome = run_route(
        pow.ALTCHA_WIDGET_HTML,
        status=200,
        solvers=solvers,
        # 求解结束后页面仍是 Cloudflare 挑战页（challenge 脚本还在）。
        page=FakePage(cf.CF_CHL_OPT_SCRIPT),
    )
    assert outcome == ChallengeOutcome("altcha", "blocked", reason="cloudflare-wall")


def test_timeout_does_not_trigger_the_final_wall_check() -> None:
    """``timeout`` 是预算语义：预算已耗尽，复核只会再多付一次页面探针。"""
    waiters, _ = recording_waiters("timeout")
    page = ExplodingContentPage(
        akamai.AKAMAI_INTERSTITIAL,
        message="timeout must not recheck the page",
    )
    outcome = run_route(
        akamai.AKAMAI_INTERSTITIAL,
        status=403,
        waiters=waiters,
        page=page,
    )
    assert outcome == ChallengeOutcome("akamai", "timeout")
    assert page.content_calls == 0


@pytest.mark.parametrize("resolution", ["captcha-required", "blocked", "ip-blocked"])
def test_negative_resolution_still_behind_a_wall_keeps_the_verdict(resolution) -> None:
    """非 ok 结论也要复核：页面现状仍有墙时保留原 resolution。"""
    waiters, _ = recording_waiters(resolution)
    outcome = run_route(
        cf.CF_HEADER_PAGE,
        headers={"cf-mitigated": "challenge"},
        status=403,
        waiters=waiters,
        page=FakePage(cf.CF_CHL_OPT_SCRIPT),
    )
    assert outcome == ChallengeOutcome("cloudflare-interstitial", resolution)


@pytest.mark.parametrize("resolution", ["captcha-required", "blocked", "ip-blocked"])
def test_negative_recheck_exception_keeps_the_verdict(resolution) -> None:
    """复核本身抛异常时静默降级：不能冒泡，也不能把结论改成 ok。"""
    waiters, _ = recording_waiters(resolution)
    page = ExplodingContentPage(
        cf.CF_TITLE_INTERSTITIAL,
        message="negative recheck failed",
    )
    outcome = run_route(
        cf.CF_TITLE_INTERSTITIAL,
        waiters=waiters,
        page=page,
    )
    assert outcome == ChallengeOutcome("cloudflare-interstitial", resolution)
    assert page.content_calls == 1


def test_solver_captcha_required_on_a_clean_page_is_upgraded_to_ok() -> None:
    """求解器判定需要人工，但页面已经自行放行：以页面现状为准。"""
    solvers, _ = recording_solvers("captcha-required")
    page = FakePage("<html><title>Owned</title><body>real content</body></html>")
    outcome = run_route(
        cf.CF_TURNSTILE_MARKUP[0],
        status=200,
        solvers=solvers,
        page=page,
    )
    assert outcome == ChallengeOutcome("cloudflare-turnstile", "ok")
    assert page.content_calls == 1


def test_waiter_ip_blocked_on_a_clean_page_is_upgraded_to_ok() -> None:
    """等待器判定 IP 被封，但页面已经自行放行：以页面现状为准。"""
    waiters, _ = recording_waiters("ip-blocked")
    page = FakePage("<html><title>Owned</title><body>real content</body></html>")
    outcome = run_route(
        cf.CF_TITLE_INTERSTITIAL,
        waiters=waiters,
        page=page,
    )
    assert outcome == ChallengeOutcome("cloudflare-interstitial", "ok")
    assert page.content_calls == 1


def test_ok_still_behind_a_wall_is_downgraded_to_blocked() -> None:
    """等待器说通过不算数：页面现状仍有墙 → blocked，reason 用 Wall.reason。"""
    waiters, _ = recording_waiters("ok")
    outcome = run_route(
        cf.CF_HEADER_PAGE,
        headers={"cf-mitigated": "challenge"},
        status=403,
        waiters=waiters,
        # 等待结束后页面仍是挑战页（challenge 脚本还在）。
        page=FakePage(cf.CF_CHL_OPT_SCRIPT),
    )
    assert outcome == ChallengeOutcome(
        "cloudflare-interstitial", "blocked", reason="cloudflare-wall"
    )


def test_ok_on_a_clean_page_stays_ok() -> None:
    """首屏响应头已经过期：终态复核只看新读到的页面内容。"""
    waiters, _ = recording_waiters("ok")
    outcome = run_route(
        cf.CF_HEADER_PAGE,
        headers={"cf-mitigated": "challenge"},
        status=403,
        waiters=waiters,
        page=FakePage("<html><title>Owned</title><body>real content</body></html>"),
    )
    assert outcome == ChallengeOutcome("cloudflare-interstitial", "ok")


def test_post_wall_watch_uses_the_final_url() -> None:
    """复核用的是等待结束后的 URL：落地在 Google sorry 页仍算墙。"""
    waiters, _ = recording_waiters("ok")
    outcome = run_route(
        akamai.AKAMAI_INTERSTITIAL,
        status=403,
        waiters=waiters,
        page=FakePage(
            "<html><body>real content</body></html>", url="https://www.google.com/sorry/index"
        ),
    )
    assert outcome == ChallengeOutcome("akamai", "blocked", reason="google-sorry-wall")


def test_shumei_ok_still_behind_a_wall_is_downgraded_to_blocked() -> None:
    """数美求解成功不算数：页面现状仍有墙 → blocked（复用终态复核）。"""
    outcome = run_route(SHUMEI_HTML, status=200, page=FakePage(cf.CF_CHL_OPT_SCRIPT))
    assert outcome == ChallengeOutcome("shumei", "blocked", reason="cloudflare-wall")


def test_geetest_without_a_marker_never_touches_the_page() -> None:
    """``none`` 页面上 HTML 没有 GeeTest 标记：evaluate 与 content 都不能多付。"""
    page = ExplodingContentPage(
        "<html><title>docs</title><body>nothing here</body></html>",
        message="router must not read content when there is no embedded marker",
    )
    outcome = run_route("<html><title>docs</title><body>nothing here</body></html>", page=page)

    assert outcome == ChallengeOutcome("none", "ok")
    assert page.scripts == []
    assert page.content_calls == 0


def test_geetest_marker_routes_into_the_embedded_channel() -> None:
    """HTML 预筛命中后才会看页面：发现 widget → 求解 → 干净页面仍报 ``ok``。"""
    page = FakePage("<html><title>Owned</title><body>real content</body></html>")

    outcome = run_route(GEETEST_HTML, page=page)

    assert outcome == ChallengeOutcome("none", "ok")
    assert any("geetest-widget" in script for script in page.scripts), page.scripts
    assert any("geetest-success" in script for script in page.scripts), page.scripts


def test_marker_with_embedded_switched_off_skips_the_channel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``solve_embedded=False`` 时即使 HTML 命中也不进入嵌入通道。

    按实现，这一分支直接返回 ``none``/``ok``，连终态复核都不跑；因此 ``content``
    也不该被读取。用探针替换 ``solve_embedded``，确认嵌入通道根本没有被调用。
    """
    page = FakePage()
    called = False

    async def embedded(page, budget, html):
        nonlocal called
        called = True
        return "ok"

    monkeypatch.setattr(challenge_router, "solve_embedded", embedded)
    outcome = run_route(GEETEST_HTML, page=page, solve_embedded=False)

    assert outcome == ChallengeOutcome("none", "ok")
    assert called is False
    assert page.scripts == []
    assert page.content_calls == 0


@pytest.mark.parametrize("resolution", ["captcha-required", "timeout"])
def test_embedded_non_ok_resolution_passes_through(
    monkeypatch: pytest.MonkeyPatch, resolution: str
) -> None:
    """embedded 通道说需要人工/超时：作为整体 resolution 立刻返回，不跑终态复核。"""

    async def embedded(page, budget, html):
        return resolution

    monkeypatch.setattr(challenge_router, "solve_embedded", embedded)
    outcome = run_route(GEETEST_HTML, page=ExplodingContentPage(GEETEST_HTML))

    assert outcome == ChallengeOutcome("none", resolution)


def test_embedded_ok_still_runs_the_final_wall_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """embedded 报 ``ok`` 之后仍要看页面现状：仍是墙就降级为 blocked。"""

    async def embedded(page, budget, html):
        return "ok"

    monkeypatch.setattr(challenge_router, "solve_embedded", embedded)
    outcome = run_route(GEETEST_HTML, page=FakePage(cf.CF_CHL_OPT_SCRIPT))

    assert outcome == ChallengeOutcome("none", "blocked", reason="cloudflare-wall")
