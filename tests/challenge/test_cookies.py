"""cookies：挑战等待器开始前的 cookie 快照。

源实现 ``trawl/packages/tiers/src/utils/cookies.ts:85-103`` 只记录
``aws-waf-token`` / ``datadome`` 的 ``domain:value``；Python 版本改成
``name -> value`` 的字典，供等待器判断“cookie 值是否在本次运行中变了”。

Playwright 的 ``context.cookies()`` 会同时返回同一名字、不同 domain 的 cookie。
快照必须留下当前 host 真正会发送的那一个，否则等待器会拿另一域名的旧值做比较。
``domain_matches`` 是这段判定的唯一入口，前导点、子域与后缀伪装都在这里处理。
"""

from __future__ import annotations

import asyncio

import pytest

from src.services.challenge.cookies import domain_matches, snapshot_cookies


def run_snapshot(page):
    """同步驱动异步 API：项目没有 pytest-asyncio，统一用 asyncio.run。"""
    return asyncio.run(snapshot_cookies(page))


URL = "https://www.example.com/article"


class FakeCookieContext:
    """只实现 ``cookies()``；测试不接触真实浏览器。"""

    def __init__(self, cookies):
        self._cookies = cookies
        self.calls = 0

    async def cookies(self):
        self.calls += 1
        return self._cookies


class FakePage:
    def __init__(self, cookies, url=URL):
        self.url = url
        self.context = FakeCookieContext(cookies)


def cookie(name, value, domain, **extra):
    return {"name": name, "value": value, "domain": domain, "path": "/", **extra}


# --------------------------------------------------------------------------- #
# domain_matches
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("host", "cookie_domain"),
    [
        ("example.com", ".example.com"),
        ("example.com", "example.com"),
        ("sub.example.com", ".example.com"),
        ("a.b.example.com", ".example.com"),
        ("example.com.", ".example.com"),
        ("WWW.Example.COM", ".example.com"),
        ("www.example.com", ".Example.Com"),
        ("www.example.com", "www.example.com"),
    ],
)
def test_domain_matches_positive(host, cookie_domain):
    assert domain_matches(host, cookie_domain) is True


@pytest.mark.parametrize(
    ("host", "cookie_domain"),
    [
        ("badexample.com", ".example.com"),
        ("example.com.evil.test", ".example.com"),
        ("example.com", "www.example.com"),
        ("sub.example.com", "example.com"),
        ("example.com", ""),
        ("", ".example.com"),
        ("example.com", "."),
        ("example.com", "..example.com"),
    ],
)
def test_domain_matches_negative(host, cookie_domain):
    assert domain_matches(host, cookie_domain) is False


# --------------------------------------------------------------------------- #
# snapshot_cookies
# --------------------------------------------------------------------------- #


def test_snapshot_returns_every_cookie_as_name_value():
    page = FakePage(
        [
            cookie("datadome", "abc", ".example.com"),
            cookie("aws-waf-token", "token", ".example.com"),
        ]
    )
    assert run_snapshot(page) == {"datadome": "abc", "aws-waf-token": "token"}


def test_snapshot_keeps_an_empty_cookie_value():
    page = FakePage([cookie("datadome", "", ".example.com")])
    assert run_snapshot(page) == {"datadome": ""}


def test_snapshot_prefers_the_cookie_for_the_current_host():
    page = FakePage(
        [
            cookie("datadome", "other-domain", ".other.test"),
            cookie("datadome", "current-domain", ".example.com"),
        ]
    )
    assert run_snapshot(page) == {"datadome": "current-domain"}


def test_snapshot_host_match_is_order_independent():
    page = FakePage(
        [
            cookie("datadome", "current-domain", ".example.com"),
            cookie("datadome", "other-domain", ".other.test"),
        ]
    )
    assert run_snapshot(page) == {"datadome": "current-domain"}


def test_snapshot_keeps_the_first_cookie_when_none_matches():
    # 没有 domain 匹配时不能凭空丢掉 cookie：等待器仍需要一个初始值做比较。
    page = FakePage(
        [
            cookie("datadome", "first", ".other.test"),
            cookie("datadome", "second", ".elsewhere.test"),
        ]
    )
    assert run_snapshot(page) == {"datadome": "first"}


def test_snapshot_uses_the_page_hostname_not_the_full_url():
    page = FakePage(
        [cookie("datadome", "abc", ".example.com")], url="https://www.example.com:8443/a/b"
    )
    assert run_snapshot(page) == {"datadome": "abc"}


def test_snapshot_host_only_cookie_matches_the_exact_host():
    page = FakePage([cookie("datadome", "exact", "www.example.com")])
    assert run_snapshot(page) == {"datadome": "exact"}


def test_snapshot_ignores_a_host_only_cookie_for_a_parent_host():
    page = FakePage(
        [
            cookie("datadome", "parent", "example.com"),
            cookie("datadome", "current", ".example.com"),
        ]
    )
    # example.com 是无前导点的 host-only cookie，不发送给 www.example.com。
    assert run_snapshot(page) == {"datadome": "current"}


def test_snapshot_rejects_a_suffix_lookalike_domain():
    page = FakePage(
        [
            cookie("datadome", "impostor", ".badexample.com"),
            cookie("datadome", "current", ".example.com"),
        ]
    )
    assert run_snapshot(page) == {"datadome": "current"}


def test_snapshot_accepts_a_cookie_without_a_domain_when_nothing_else_matches():
    page = FakePage([cookie("datadome", "no-domain", "")])
    assert run_snapshot(page) == {"datadome": "no-domain"}


def test_snapshot_with_no_cookies_is_empty():
    assert run_snapshot(FakePage([])) == {}


def test_snapshot_with_missing_url_still_returns_cookies():
    page = FakePage([cookie("datadome", "abc", ".example.com")], url="")
    assert run_snapshot(page) == {"datadome": "abc"}


@pytest.mark.parametrize(
    "malformed",
    [
        None,
        "not-a-cookie",
        {},
        {"name": "", "value": "x", "domain": ".example.com"},
        {"name": "datadome", "domain": ".example.com"},
        {"name": "datadome", "value": None, "domain": ".example.com"},
    ],
)
def test_snapshot_skips_malformed_entries(malformed):
    page = FakePage([malformed, cookie("datadome", "abc", ".example.com")])
    assert run_snapshot(page) == {"datadome": "abc"}


def test_snapshot_awaits_context_cookies_once():
    page = FakePage([cookie("datadome", "abc", ".example.com")])
    run_snapshot(page)
    assert page.context.calls == 1
