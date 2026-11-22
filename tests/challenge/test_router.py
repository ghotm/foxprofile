"""``route_challenge`` 的分派契约。

这里只验证"谁来做"和"做完之后如何定案"：每种挑战类型必须交给正确的等待器，
页面内嵌 widget 一律不碰等待器，等待器报 ``ok`` 之后还要用页面现状复核一次。
等待器本身的行为由 ``tests/challenge/test_waiters.py`` 覆盖。
"""

from __future__ import annotations

import asyncio

import pytest

from src.services.challenge import CHALLENGE_TYPES, Budget, ChallengeOutcome
from src.services.challenge.router import DEFAULT_WAITERS, PAGE_CAPTCHA_TYPES, route_challenge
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


class FakePage:
    """只提供 router 用得到的页面表面。"""

    def __init__(self, html: str = "", url: str = URL) -> None:
        self.url = url
        self.html = html

    async def content(self) -> str:
        return self.html

    async def title(self) -> str:
        return "T"


class ExplodingContentPage(FakePage):
    """终态复核不该被调用时用：读内容即失败。"""

    async def content(self) -> str:
        raise AssertionError("post-ok wall check must not run")


def run_route(
    html: str | None,
    *,
    headers: dict[str, str] | None = None,
    status: int | None = None,
    page: FakePage | None = None,
    click_enabled: bool = False,
    waiters: dict | None = None,
    budget: Budget | None = None,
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


def test_every_challenge_type_is_covered() -> None:
    """16 类都必须有归宿：等待器、页面内 captcha 直报，或 none。"""
    covered = set(DEFAULT_WAITERS) | set(PAGE_CAPTCHA_TYPES) | {"none"}
    assert covered == set(CHALLENGE_TYPES)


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
    ("challenge_type", "html", "status"),
    [
        ("cloudflare-turnstile", cf.CF_TURNSTILE_MARKUP[0], 200),
        ("hcaptcha", '<div class="h-captcha"></div>', 200),
        ("recaptcha", '<div class="g-recaptcha" data-sitekey="owned"></div>', 200),
        ("cap", '<cap-widget data-cap-api-endpoint="/api/"></cap-widget>', 200),
        ("shumei", '<div class="smCaptcha"></div>', 200),
        ("altcha", pow.ALTCHA_WIDGET_HTML, 200),
        ("friendly-captcha", pow.FRIENDLY_CAPTCHA_WIDGET_HTML, 200),
        ("duckduckgo", duckduckgo.DUCKDUCKGO_ANOMALY_CHALLENGE, 202),
    ],
)
def test_page_widgets_report_captcha_required_without_a_waiter(
    challenge_type, html, status
) -> None:
    """页面内 widget 不是墙：M3 不解，直接报 captcha-required，绝不进等待器。"""
    waiters, calls = idle_waiters()
    outcome = run_route(html, status=status, waiters=waiters)
    assert outcome == ChallengeOutcome(challenge_type, "captcha-required")
    assert calls == []


@pytest.mark.parametrize("resolution", ["timeout", "ip-blocked", "captcha-required", "blocked"])
def test_non_ok_resolution_passes_through_without_a_wall_check(resolution) -> None:
    waiters, _ = recording_waiters(resolution)
    outcome = run_route(
        akamai.AKAMAI_INTERSTITIAL,
        status=403,
        waiters=waiters,
        page=ExplodingContentPage(akamai.AKAMAI_INTERSTITIAL),
    )
    assert outcome == ChallengeOutcome("akamai", resolution)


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
