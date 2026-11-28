"""等待器状态机的离线测试。

全部用 fake page：``content`` / ``cookies`` / ``title`` 都是"按调用次数取值，
取完后停在最后一帧"，所以一个 fake 就能演一段多帧状态机。预算给得很小
（30-500ms）+ ``poll_ms=1``，测试不 sleep 真实时间。
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from src.services.challenge.budget import Budget
from src.services.challenge.waiters import (
    wait_akamai,
    wait_anubis,
    wait_awswaf,
    wait_cloudflare,
    wait_datadome,
    wait_ddosguard,
    wait_imperva,
)
from tests.challenge.fixtures.akamai import AKAMAI_INTERSTITIAL
from tests.challenge.fixtures.anubis import ANUBIS_CHALLENGE, ANUBIS_DENIED
from tests.challenge.fixtures.aws_waf import AWS_WAF_CAPTCHA_HTML, AWS_WAF_CHALLENGE_HTML
from tests.challenge.fixtures.cloudflare import CF_CHALLENGE_FORM
from tests.challenge.fixtures.datadome import (
    DATADOME_CAPTCHA,
    DATADOME_JSON_HARD_BLOCK,
)
from tests.challenge.fixtures.ddos_guard import DDOS_GUARD_INTERSTITIAL
from tests.challenge.fixtures.imperva import IMPERVA_DOCS, IMPERVA_SCRIPT_WALL

URL = "https://example.test/page"
CLEAN = "<html><head><title>Example</title></head><body><h1>Hello</h1></body></html>"


def run(coro: Any) -> Any:
    return asyncio.run(coro)


class _FakeContext:
    def __init__(self, page: _FakePage) -> None:
        self._page = page

    async def cookies(self) -> list[dict[str, object]]:
        return self._page.next_cookies()


class _FakeLocator:
    def __init__(self, page: _FakePage, selector: str) -> None:
        self._page = page
        self._selector = selector

    @property
    def first(self) -> _FakeLocator:
        return self

    async def is_visible(self) -> bool:
        self._page.visibility_checks += 1
        steps = self._page._visible_steps
        index = min(self._page.visibility_checks - 1, len(steps) - 1)
        return bool(steps[index])


class _FakePage:
    def __init__(
        self,
        html: str | list[str] = "",
        *,
        url: str = URL,
        title: str | list[str] = "",
        cookie_steps: list[list[dict[str, object]]] | None = None,
        visible: list[bool] | None = None,
    ) -> None:
        self.url = url
        self._html_steps = html if isinstance(html, list) else [html]
        self._title_steps = title if isinstance(title, list) else [title]
        self._cookie_steps = cookie_steps or [[]]
        self._visible_steps = visible or [True]
        self._html_index = 0
        self._title_index = 0
        self._cookie_index = 0
        self.content_calls = 0
        self.visibility_checks = 0
        self.goto_calls: list[str] = []
        self.load_state_calls: list[str] = []
        self.context = _FakeContext(self)

    @staticmethod
    def _step(steps: list[Any], index: int) -> Any:
        return steps[min(index, len(steps) - 1)]

    async def content(self) -> str:
        self.content_calls += 1
        value = self._step(self._html_steps, self._html_index)
        self._html_index += 1
        return value

    async def title(self) -> str:
        value = self._step(self._title_steps, self._title_index)
        self._title_index += 1
        return value

    def next_cookies(self) -> list[dict[str, object]]:
        value = self._step(self._cookie_steps, self._cookie_index)
        self._cookie_index += 1
        return list(value)

    async def goto(self, url: str, **kwargs: object) -> None:
        self.goto_calls.append(url)

    async def wait_for_load_state(self, state: str = "load", **kwargs: object) -> None:
        self.load_state_calls.append(state)

    def locator(self, selector: str) -> _FakeLocator:
        return _FakeLocator(self, selector)


def cookie(name: str, value: str, domain: str = ".example.test") -> dict[str, object]:
    return {"name": name, "value": value, "domain": domain}


# ---------------------------------------------------------------- 预算耗尽


@pytest.mark.parametrize(
    "waiter",
    [
        lambda page, budget: wait_cloudflare(page, budget, url=URL, poll_ms=1),
        lambda page, budget: wait_imperva(page, budget, url=URL, poll_ms=1),
        lambda page, budget: wait_akamai(page, budget, url=URL, poll_ms=1),
        lambda page, budget: wait_ddosguard(page, budget, url=URL, poll_ms=1),
        lambda page, budget: wait_awswaf(page, budget, url=URL, poll_ms=1),
        lambda page, budget: wait_datadome(page, budget, url=URL, poll_ms=1),
        lambda page, budget: wait_anubis(page, budget, poll_ms=1),
    ],
)
def test_exhausted_budget_returns_timeout_without_touching_the_page(waiter):
    page = _FakePage(CLEAN)
    assert run(waiter(page, Budget(0))) == "timeout"
    assert page.content_calls == 0
    assert page.goto_calls == []


# ---------------------------------------------------------------- Cloudflare


def test_cloudflare_two_clean_polls_is_ok():
    page = _FakePage(CLEAN)
    assert run(wait_cloudflare(page, Budget(2000), url=URL, poll_ms=1)) == "ok"
    assert page.load_state_calls == ["load"]
    assert page.goto_calls == []


def test_cloudflare_wall_that_never_clears_times_out():
    # 预算耗尽只说明"没等到"，不等于站点确定性封禁（与源实现一致）。
    page = _FakePage(CF_CHALLENGE_FORM, title="Just a moment...")
    assert run(wait_cloudflare(page, Budget(30), url=URL, poll_ms=1)) == "timeout"


def test_cloudflare_title_that_only_contains_a_keyword_is_not_active():
    # 标题只是"包含" just a moment，页面本身干净：不能判成挑战页。
    page = _FakePage(CLEAN, title="My blog: just a moment of silence")
    assert run(wait_cloudflare(page, Budget(2000), url=URL, poll_ms=1)) == "ok"


def test_cloudflare_real_challenge_title_is_active():
    # 干净文档 + 标准挑战标题：标题本身就是 active 信号。
    page = _FakePage(CLEAN, title="Checking your browser before accessing example.test")
    assert run(wait_cloudflare(page, Budget(30), url=URL, poll_ms=1)) == "timeout"


def test_cloudflare_single_clean_frame_before_wall_does_not_return_ok():
    # 第一帧干净、第二帧仍是挑战：stable_polls=2 不允许提前返回 ok。
    page = _FakePage([CLEAN, CF_CHALLENGE_FORM], title="Example")
    assert run(wait_cloudflare(page, Budget(30), url=URL, poll_ms=1)) == "timeout"


def test_cloudflare_error_url_is_ip_blocked():
    page = _FakePage(CLEAN, url="https://example.test/cdn-cgi/error/1020")
    assert run(wait_cloudflare(page, Budget(2000), url=URL, poll_ms=1)) == "ip-blocked"


def test_cloudflare_clearance_without_redirect_renavigates_once_then_blocks():
    page = _FakePage(
        CF_CHALLENGE_FORM,
        title="Just a moment...",
        cookie_steps=[[cookie("cf_clearance", "v1")]],
    )
    result = run(wait_cloudflare(page, Budget(500), url=URL, poll_ms=1, clearance_grace_ms=0))
    assert result == "ip-blocked"
    assert page.goto_calls == [URL]


def test_cloudflare_clearance_renavigation_keeps_watching_until_the_page_clears():
    # 重导航后仍是挑战页不能立刻判 ip-blocked：CF 间歇页可能过几帧才自行放行。
    page = _FakePage(
        [CF_CHALLENGE_FORM, CF_CHALLENGE_FORM, CLEAN],
        title=["Just a moment...", "Just a moment...", "Just a moment...", "Example"],
        cookie_steps=[[cookie("cf_clearance", "v1")]],
    )
    result = run(wait_cloudflare(page, Budget(2000), url=URL, poll_ms=1, clearance_grace_ms=0))
    assert result == "ok"
    assert page.goto_calls == [URL]


def test_cloudflare_clearance_renavigation_blocks_only_when_the_deadline_expires():
    page = _FakePage(
        CF_CHALLENGE_FORM,
        title="Just a moment...",
        cookie_steps=[[cookie("cf_clearance", "v1")]],
    )
    result = run(wait_cloudflare(page, Budget(200), url=URL, poll_ms=1, clearance_grace_ms=0))
    assert result == "ip-blocked"
    assert page.goto_calls == [URL]


def test_cloudflare_without_clearance_never_reports_ip_blocked():
    # 没有 clearance 就没有"重导航后仍被拒"的证据：预算耗尽只能是 timeout。
    page = _FakePage(CF_CHALLENGE_FORM, title="Just a moment...")
    result = run(wait_cloudflare(page, Budget(200), url=URL, poll_ms=1, clearance_grace_ms=0))
    assert result == "timeout"
    assert page.goto_calls == []


# ---------------------------------------------------------------- Imperva


def test_imperva_clean_first_read_is_ok():
    page = _FakePage(IMPERVA_DOCS)
    assert run(wait_imperva(page, Budget(2000), url=URL, poll_ms=1)) == "ok"
    assert page.load_state_calls == ["networkidle"]


def test_imperva_empty_document_is_blocked():
    page = _FakePage("")
    assert run(wait_imperva(page, Budget(30), url=URL, poll_ms=1)) == "blocked"


def test_imperva_sensor_cookie_then_still_wall_is_ip_blocked():
    page = _FakePage(
        IMPERVA_SCRIPT_WALL,
        cookie_steps=[[cookie("reese84", "sensor")]],
    )
    # Imperva 启动时先 sleep 1s 等 sensor JS，所以预算要给够这 1s。
    result = run(wait_imperva(page, Budget(1500), url=URL, poll_ms=1, sensor_grace_ms=0))
    assert result == "ip-blocked"
    assert page.goto_calls == [URL]


# ---------------------------------------------------------------- Akamai


def test_akamai_clean_first_read_is_ok():
    page = _FakePage(CLEAN)
    assert run(wait_akamai(page, Budget(2000), url=URL, poll_ms=1)) == "ok"


def test_akamai_valid_abck_but_still_wall_is_ip_blocked():
    page = _FakePage(
        AKAMAI_INTERSTITIAL,
        cookie_steps=[[cookie("_abck", "abc~0~xyz")]],
    )
    result = run(
        wait_akamai(page, Budget(400), url=URL, poll_ms=1, boot_grace_ms=0, nav_grace_ms=0)
    )
    assert result == "ip-blocked"
    assert page.goto_calls == [URL]


def test_akamai_abck_second_segment_minus_one_is_not_clearance():
    page = _FakePage(
        AKAMAI_INTERSTITIAL,
        cookie_steps=[[cookie("_abck", "abc~-1~xyz")]],
    )
    assert run(wait_akamai(page, Budget(40), url=URL, poll_ms=1, boot_grace_ms=0)) == "timeout"
    assert page.goto_calls == []


# ---------------------------------------------------------------- DDoS-Guard


def test_ddosguard_clean_document_is_ok():
    page = _FakePage(CLEAN)
    assert run(wait_ddosguard(page, Budget(2000), url=URL, poll_ms=1)) == "ok"


def test_ddosguard_clearance_with_persistent_wall_is_ip_blocked():
    page = _FakePage(
        DDOS_GUARD_INTERSTITIAL,
        cookie_steps=[[cookie("__ddg2_", "clearance")]],
    )
    result = run(
        wait_ddosguard(
            page,
            Budget(400),
            url=URL,
            poll_ms=1,
            renavigation_grace_ms=0,
            renavigation_interval_ms=0,
            max_renavigations=1,
        )
    )
    assert result == "ip-blocked"
    assert page.goto_calls == [URL]


def test_ddosguard_prefixed_clearance_cookie_is_recognized():
    # 源实现按前缀 /^__ddg[25]_/ 匹配，Playwright 里的名字可能带后缀。
    page = _FakePage(
        DDOS_GUARD_INTERSTITIAL,
        cookie_steps=[[cookie("__ddg2_abc", "clearance")]],
    )
    result = run(
        wait_ddosguard(
            page,
            Budget(400),
            url=URL,
            poll_ms=1,
            renavigation_grace_ms=0,
            renavigation_interval_ms=0,
            max_renavigations=1,
        )
    )
    assert result == "ip-blocked"
    assert page.goto_calls == [URL]


def test_ddosguard_empty_document_never_counts_as_clearance():
    page = _FakePage("")
    assert run(wait_ddosguard(page, Budget(30), url=URL, poll_ms=1)) == "timeout"


# ---------------------------------------------------------------- AWS WAF


def test_awswaf_captcha_page_is_captcha_required():
    page = _FakePage(AWS_WAF_CAPTCHA_HTML)
    assert run(wait_awswaf(page, Budget(2000), url=URL, poll_ms=1)) == "captcha-required"


def test_awswaf_new_token_with_two_clean_polls_is_ok():
    page = _FakePage(CLEAN, cookie_steps=[[cookie("aws-waf-token", "new")]])
    result = run(
        wait_awswaf(page, Budget(2000), url=URL, poll_ms=1, initial={"aws-waf-token": "old"})
    )
    assert result == "ok"


def test_awswaf_single_clean_frame_before_wall_does_not_return_ok():
    # 第一帧干净、第二帧仍是挑战：stable_polls=2 不允许提前返回 ok。
    page = _FakePage([CLEAN, AWS_WAF_CHALLENGE_HTML])
    assert run(wait_awswaf(page, Budget(30), url=URL, poll_ms=1)) == "timeout"


def test_awswaf_token_but_wall_until_deadline_is_ip_blocked():
    page = _FakePage(
        AWS_WAF_CHALLENGE_HTML,
        cookie_steps=[[cookie("aws-waf-token", "new")]],
    )
    result = run(
        wait_awswaf(page, Budget(30), url=URL, poll_ms=1, initial={"aws-waf-token": "old"})
    )
    assert result == "ip-blocked"


# ---------------------------------------------------------------- DataDome


def test_datadome_hard_block_is_ip_blocked():
    page = _FakePage(DATADOME_JSON_HARD_BLOCK)
    assert run(wait_datadome(page, Budget(2000), url=URL, poll_ms=1)) == "ip-blocked"


def test_datadome_interactive_captcha_is_captcha_required():
    page = _FakePage(DATADOME_CAPTCHA)
    assert run(wait_datadome(page, Budget(2000), url=URL, poll_ms=1)) == "captcha-required"


def test_datadome_new_cookie_with_two_clean_polls_is_ok():
    page = _FakePage(CLEAN, cookie_steps=[[cookie("datadome", "new")]])
    result = run(wait_datadome(page, Budget(2000), url=URL, poll_ms=1, initial={"datadome": "old"}))
    assert result == "ok"


# ---------------------------------------------------------------- Anubis


def test_anubis_challenge_page_times_out():
    page = _FakePage(ANUBIS_CHALLENGE)
    assert run(wait_anubis(page, Budget(40), poll_ms=1)) == "timeout"


def test_anubis_denied_page_is_blocked():
    # DENY 页（version + reject.webp）是终态，不该退化成一整轮 timeout。
    page = _FakePage(ANUBIS_DENIED)
    assert run(wait_anubis(page, Budget(2000), poll_ms=1)) == "blocked"


def test_anubis_destination_content_twice_on_same_url_is_ok():
    page = _FakePage(CLEAN)
    assert run(wait_anubis(page, Budget(2000), poll_ms=1)) == "ok"


def test_anubis_network_error_page_is_blocked():
    page = _FakePage(CLEAN, url="about:neterror?e=dnsNotFound")
    assert run(wait_anubis(page, Budget(2000), poll_ms=1)) == "blocked"
