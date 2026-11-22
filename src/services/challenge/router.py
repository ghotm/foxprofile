"""挑战分派：把检测结果交给对应的等待器，并在等待器报 ``ok`` 之后复核终态。

这个模块**只做分派**，不含任何浏览器交互细节：页面由调用方传入，等待器只经
``WaitPage`` 协议使用它；Cloudflare 的点击链路通过 ``click`` 回调挂进等待器，
因此这里不 import playwright，也不关心挑战帧长什么样。

分派表是模块级常量，调用方可以用 ``waiters=`` 覆盖其中任意一项——测试因此
不必伪造整条等待链路，只要换掉关心的那一个等待器。

两条与源实现对齐、但容易被忽略的规则：

- **页面内嵌 widget 不是墙**。Turnstile / hCaptcha / reCAPTCHA / CAP / ALTCHA /
  Friendly Captcha / 数美 / DuckDuckGo 的异常页都要人（或后续批次的 solver）
  在页面里操作，等待器只会空转到超时，所以直接报 ``captcha-required``。
- **``ok`` 之后仍要看一眼页面**。等待器的通过证据（``cf_clearance``、标题轮询）
  可能早于一次没跟上的跳转，``persistent_browser_wall`` 用等待结束后的页面内容
  与 URL 做最后裁决；仍是墙就把 ``resolution`` 降级成 ``blocked``。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from .browser_wall import persistent_browser_wall
from .budget import Budget
from .detect import detect_challenge_type
from .types import ChallengeOutcome, ChallengeType, Resolution
from .waiters import (
    wait_akamai,
    wait_anubis,
    wait_awswaf,
    wait_cloudflare,
    wait_datadome,
    wait_ddosguard,
    wait_imperva,
)
from .waiters.cloudflare_click import click_cloudflare

# 归一化后的等待器签名：前两个位置参数是页面与预算，其余关键字由 router 填。
# 真实等待器的参数各不相同（有的收 ``initial``、有的只收 ``url``），下面的
# 小适配器负责把统一签名翻译成各自需要的形状。
ChallengeWaiter = Callable[..., Awaitable[Resolution]]


async def _cloudflare(
    page: Any,
    budget: Budget,
    *,
    url: str,
    headers: Mapping[str, str] | None,
    click: Callable[[], Awaitable[object]] | None,
) -> Resolution:
    """Cloudflare 间歇页：响应头交给检测器，点击回调交给等待器节流驱动。"""
    return await wait_cloudflare(
        page,
        budget,
        url=url,
        headers_fn=lambda: headers or {},
        click=click,
    )


async def _imperva(
    page: Any,
    budget: Budget,
    *,
    url: str,
    headers: Mapping[str, str] | None,
    click: Callable[[], Awaitable[object]] | None,
) -> Resolution:
    return await wait_imperva(page, budget, url=url)


async def _akamai(
    page: Any,
    budget: Budget,
    *,
    url: str,
    headers: Mapping[str, str] | None,
    click: Callable[[], Awaitable[object]] | None,
) -> Resolution:
    return await wait_akamai(page, budget, url=url)


async def _ddosguard(
    page: Any,
    budget: Budget,
    *,
    url: str,
    headers: Mapping[str, str] | None,
    click: Callable[[], Awaitable[object]] | None,
) -> Resolution:
    return await wait_ddosguard(page, budget, url=url)


async def _awswaf(
    page: Any,
    budget: Budget,
    *,
    url: str,
    headers: Mapping[str, str] | None,
    click: Callable[[], Awaitable[object]] | None,
) -> Resolution:
    return await wait_awswaf(page, budget, url=url)


async def _datadome(
    page: Any,
    budget: Budget,
    *,
    url: str,
    headers: Mapping[str, str] | None,
    click: Callable[[], Awaitable[object]] | None,
) -> Resolution:
    return await wait_datadome(page, budget, url=url)


async def _anubis(
    page: Any,
    budget: Budget,
    *,
    url: str,
    headers: Mapping[str, str] | None,
    click: Callable[[], Awaitable[object]] | None,
) -> Resolution:
    return await wait_anubis(page, budget, url=url)


# 需要"等它自己过去"的类型 → 专用等待器。DataDome 的滑块与硬封、AWS WAF 的
# CAPTCHA 形态由各自等待器内部立刻返回终态，router 不再重复判断。
DEFAULT_WAITERS: dict[ChallengeType, ChallengeWaiter] = {
    "cloudflare-interstitial": _cloudflare,
    "imperva": _imperva,
    "akamai": _akamai,
    "ddos-guard": _ddosguard,
    "aws-waf": _awswaf,
    "datadome": _datadome,
    "anubis": _anubis,
}

# 页面内 widget：M3 不调用等待器，也不尝试点击，统一让调用方去解（后续批次）。
# 这些是页面内容而不是拦截墙，等下去只会白白消耗掉整个预算。
PAGE_CAPTCHA_TYPES: dict[ChallengeType, Resolution] = {
    "cloudflare-turnstile": "captcha-required",
    "hcaptcha": "captcha-required",
    "recaptcha": "captcha-required",
    "cap": "captcha-required",
    "shumei": "captcha-required",
    "altcha": "captcha-required",
    "friendly-captcha": "captcha-required",
    "duckduckgo": "captcha-required",
}


def _click_callback(page: Any, budget: Budget) -> Callable[[], Awaitable[object]]:
    """把 Cloudflare 四段点击链路包成等待器要的无参回调。"""

    async def click() -> object:
        return await click_cloudflare(page, budget)

    return click


async def _content(page: Any) -> str:
    """终态复核用的页面内容；导航中读不到就当作空文档。"""
    try:
        return await page.content()
    except Exception:
        return ""


# 这几个状态码在首屏上就是"这是墙"的证据，但等待结束之后它属于旧响应；
# 其余状态（2xx/3xx）仍然能说明文档加载成功，Anubis 的复核需要它。
_STALE_WALL_STATUSES = frozenset({403, 429, 503})


def _final_status(status: int | None) -> int | None:
    """终态复核用的状态码：首屏的墙状态码视为过期，其余原样保留。"""
    return None if status in _STALE_WALL_STATUSES else status


async def route_challenge(
    page: Any,
    budget: Budget,
    *,
    url: str,
    headers: Mapping[str, str] | None,
    status: int | None,
    html: str | None,
    click_enabled: bool,
    waiters: Mapping[ChallengeType, ChallengeWaiter] | None = None,
) -> ChallengeOutcome:
    """按检测结果分派挑战处理，返回类型与最终归宿。

    ``html`` / ``headers`` / ``status`` 是 ``goto`` 之后那一份响应；``url`` 是
    请求的目标地址。等待器返回 ``ok`` 后会重新读取页面内容与当前 URL 复核：
    仍有墙则降级为 ``blocked``，``reason`` 取 ``Wall.reason``。
    """
    challenge = detect_challenge_type(html, headers, status)
    if challenge == "none":
        # 没有墙：一行浏览器交互都不该发生。
        return ChallengeOutcome("none", "ok")

    page_resolution = PAGE_CAPTCHA_TYPES.get(challenge)
    if page_resolution is not None:
        return ChallengeOutcome(challenge, page_resolution)

    table: dict[ChallengeType, ChallengeWaiter] = {**DEFAULT_WAITERS, **(waiters or {})}
    waiter = table.get(challenge)
    if waiter is None:
        # 新增类型却忘了登记：不能当成通过，也不要静默空转。
        return ChallengeOutcome(challenge, "blocked", reason=f"no waiter for {challenge}")

    # 点击链路只属于 Cloudflare：其它厂商的等待器没有可点的 widget。
    click = (
        _click_callback(page, budget)
        if click_enabled and challenge == "cloudflare-interstitial"
        else None
    )
    resolution = await waiter(page, budget, url=url, headers=headers, click=click)
    if resolution != "ok":
        return ChallengeOutcome(challenge, resolution)

    # 首屏响应的 status/headers 在等待结束后已经过期（挑战通过往往伴随新的
    # 主文档响应），拿它们复核会把刚通过的页面误判成墙：
    # - 响应头里的 ``cf-mitigated`` 只在首次挑战响应上，之后不会更新，一律不传；
    # - 403/429/503 同理；2xx/3xx 仍是"文档成功"的有效证据，Anubis 复核要用。
    wall = persistent_browser_wall(
        await _content(page),
        getattr(page, "url", "") or url,
        None,
        _final_status(status),
        challenge,
    )
    if wall is not None:
        return ChallengeOutcome(challenge, "blocked", reason=wall.reason)
    return ChallengeOutcome(challenge, "ok")
