"""挑战分派：把检测结果交给对应的等待器/求解器，并在报 ``ok`` 之后复核终态。

这个模块**只做分派**，不含任何浏览器交互细节：页面由调用方传入，等待器只经
``WaitPage`` 协议使用它；Cloudflare 的点击链路通过 ``click`` 回调挂进等待器，
因此这里不 import playwright，也不关心挑战帧长什么样。

分派表是模块级常量，调用方可以用 ``waiters=`` / ``solvers=`` 覆盖其中任意一项
——测试因此不必伪造整条等待链路，只要换掉关心的那一个执行者。

与源实现对齐、但容易被忽略的规则：

- **等待器与求解器职责不同**。前者等墙自己过去（``cf_clearance``、标题轮询），
  后者只驱动页面内的 widget（Turnstile 独立 widget、ALTCHA、Friendly、CAP、数美），
 然后把控制权交回同一套终态复核。求解器只触发、不写回 DOM。
- **GeeTest 走"页面内 widget"通道**（:mod:`.solvers.embedded`）。它没有自己的
  ``ChallengeType``，检测结果是 ``none``；因此先用 HTML 正则预筛，命中才碰页面。
- **还没有求解器的 widget 不是墙**。hCaptcha / reCAPTCHA / DuckDuckGo 的异常页都
  要人（或后续批次的 solver）在页面里操作，等待只会空转到超时，所以直接报
  ``captcha-required``。
- **``ok`` 之后仍要看一眼页面**。等待器/求解器的通过证据（``cf_clearance``、
  标题轮询、隐藏 input 的 token）可能早于一次没跟上的跳转，
  ``persistent_browser_wall`` 用结束后的页面内容与 URL 做最后裁决；仍是墙就把
  ``resolution`` 降级成 ``blocked``。
- **非 ``ok`` 结论也要看一眼页面**。CF 间歇页可能在判定之后自行放行，
  ``captcha-required`` / ``blocked`` / ``ip-blocked`` 若在终态复核里看不到墙，
  就升级为 ``ok``；``timeout`` 是预算语义，不参与这次复核。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from src.core.logging import get_logger

from .browser_wall import persistent_browser_wall
from .budget import Budget
from .detect import detect_challenge_type
from .solvers import solve_altcha, solve_cap, solve_friendly, solve_shumei
from .solvers.embedded import has_embedded_marker, solve_embedded
from .types import ChallengeOutcome, ChallengeType, Resolution
from .waiters import (
    wait_akamai,
    wait_anubis,
    wait_awswaf,
    wait_cloudflare,
    wait_datadome,
    wait_ddosguard,
    wait_imperva,
    wait_turnstile_widget,
)
from .waiters.cloudflare_click import click_cloudflare

# 归一化后的等待器/求解器签名：前两个位置参数是页面与预算，其余关键字由 router
# 填。真实实现的参数各不相同（有的收 ``initial``、有的只收 ``url``），下面的
# 小适配器负责把统一签名翻译成各自需要的形状。
ChallengeWaiter = Callable[..., Awaitable[Resolution]]
ChallengeSolver = Callable[..., Awaitable[Resolution]]

logger = get_logger("challenge.router")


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


async def _turnstile(
    page: Any,
    budget: Budget,
    *,
    url: str,
    headers: Mapping[str, str] | None,
    click: Callable[[], Awaitable[object]] | None,
) -> Resolution:
    """页面内嵌的 Turnstile widget：等 token，点击由调用方按需注入。"""
    return await wait_turnstile_widget(page, budget, click=click)


async def _altcha(
    page: Any,
    budget: Budget,
    *,
    url: str,
    headers: Mapping[str, str] | None,
    click: Callable[[], Awaitable[object]] | None,
) -> Resolution:
    return await solve_altcha(page, budget)


async def _friendly(
    page: Any,
    budget: Budget,
    *,
    url: str,
    headers: Mapping[str, str] | None,
    click: Callable[[], Awaitable[object]] | None,
) -> Resolution:
    return await solve_friendly(page, budget)


async def _cap(
    page: Any,
    budget: Budget,
    *,
    url: str,
    headers: Mapping[str, str] | None,
    click: Callable[[], Awaitable[object]] | None,
) -> Resolution:
    return await solve_cap(page, budget)


async def _shumei(
    page: Any,
    budget: Budget,
    *,
    url: str,
    headers: Mapping[str, str] | None,
    click: Callable[[], Awaitable[object]] | None,
) -> Resolution:
    return await solve_shumei(page, budget)


# 页面内 widget → 各自只触发、不写回的求解器。它们需要的是页面 DOM（``evaluate``
# 与 CAP 的坐标点击），而不是等待器的 ``WaitPage``；统一签名由上面的适配器补齐。
DEFAULT_SOLVERS: dict[ChallengeType, ChallengeSolver] = {
    "cloudflare-turnstile": _turnstile,
    "altcha": _altcha,
    "friendly-captcha": _friendly,
    "cap": _cap,
    "shumei": _shumei,
}

# 还没有求解器的页面内 widget：hCaptcha / reCAPTCHA 与 DuckDuckGo 的异常页都是
# 页面内容而不是拦截墙，等下去只会白白消耗掉整个预算，所以直接报 captcha-required。
PAGE_CAPTCHA_TYPES: dict[ChallengeType, Resolution] = {
    "hcaptcha": "captcha-required",
    "recaptcha": "captcha-required",
    "duckduckgo": "captcha-required",
}


def _click_callback(page: Any, budget: Budget) -> Callable[[], Awaitable[object]]:
    """把 Cloudflare 四段点击链路包成等待器要的无参回调。"""

    async def click() -> object:
        return await click_cloudflare(page, budget)

    return click


def _turnstile_click_callback(page: Any, budget: Budget) -> Callable[[], Awaitable[object]]:
    """Turnstile widget 的点击回调：源实现明确 ``allowKeyboard=false``。"""

    async def click() -> object:
        return await click_cloudflare(page, budget, allow_keyboard=False)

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


async def _final_outcome(
    page: Any, *, url: str, status: int | None, challenge: ChallengeType
) -> ChallengeOutcome:
    """读结束后的页面内容与 URL 做终态复核；仍是墙就降级为 ``blocked``。"""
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


# 这些结论可能在页面自行放行之后才返回：CF 间歇页不保证等待器看到的就是终态。
_NEGATIVE_RESOLUTIONS = frozenset({"captcha-required", "blocked", "ip-blocked"})


async def _confirm_negative_outcome(
    page: Any,
    *,
    url: str,
    status: int | None,
    challenge: ChallengeType,
    resolution: Resolution,
) -> ChallengeOutcome:
    """非 ``ok`` 结论的终态复核：页面已经没有墙就升级为 ``ok``。

    与 :func:`_final_outcome` 的区别是这里保留原 ``resolution`` 而不是降级：
    复核只是给等待器/求解器一次"看走眼"的纠正机会。``page.content()`` 或复核
    自身抛异常时静默降级，不能把异常冒泡到 REST，也不能把结论改成 ``ok``。
    """
    try:
        html = await page.content()
        wall = persistent_browser_wall(
            html,
            getattr(page, "url", "") or url,
            None,
            _final_status(status),
            challenge,
        )
    except Exception as exc:  # noqa: BLE001 - 复核失败只保留原结论
        logger.debug("非 ok 结论复核失败，保留 %s：%s", resolution, type(exc).__name__)
        return ChallengeOutcome(challenge, resolution)
    if wall is None:
        return ChallengeOutcome(challenge, "ok")
    return ChallengeOutcome(challenge, resolution)


async def _embedded_outcome(
    page: Any, budget: Budget, *, url: str, status: int | None, html: str | bytes | None
) -> ChallengeOutcome:
    """``challenge == "none"`` 时的 embedded 通道（GeeTest 等页面内 widget）。

    ``html`` 与 :func:`~.solvers.embedded.has_embedded_marker` 同契约，接受
    ``str``、``bytes`` 或 ``None``，不在这里假设调用方一定给 ``str``。

    ``ok`` 既可能是"解出来了"也可能是"没尝试"：两种情况都交给终态复核，由页面
    现状决定最终归宿；其它 resolution 是定论，原样返回。
    """
    try:
        resolution = await solve_embedded(page, budget, html)
    except Exception as exc:  # noqa: BLE001 - 求解器异常不能冒泡到 REST
        logger.debug("embedded 求解器异常，交回人工：%s", type(exc).__name__)
        return ChallengeOutcome("none", "captcha-required")
    if resolution != "ok":
        return ChallengeOutcome("none", resolution)
    return await _final_outcome(page, url=url, status=status, challenge="none")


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
    solvers: Mapping[ChallengeType, ChallengeSolver] | None = None,
    solve_embedded: bool = True,
) -> ChallengeOutcome:
    """按检测结果分派挑战处理，返回类型与最终归宿。

    ``html`` / ``headers`` / ``status`` 是 ``goto`` 之后那一份响应；``url`` 是
    请求的目标地址。等待器/求解器返回 ``ok`` 后会重新读取页面内容与当前 URL
    复核：仍有墙则降级为 ``blocked``，``reason`` 取 ``Wall.reason``。返回
    ``captcha-required`` / ``blocked`` / ``ip-blocked`` 时同样复核一次：页面已经
    没有墙就升级为 ``ok``（CF 间歇页可能在判定之后才自行放行）。``timeout`` 是
    预算语义，不参与复核。

    分派顺序：等待器表 → 求解器表 → 仍未接线的 ``PAGE_CAPTCHA_TYPES`` →
    ``blocked``。默认两张表由不同执行者组成且互不重叠，覆盖参数只影响自己那张表；
    如果调用方通过覆盖参数让同一类型同时落进两张表，等待器优先（表顺序即语义），
    不会再调用求解器。

    检测为 ``none`` 时通常立刻返回；若 ``solve_embedded`` 为真且 HTML 命中
    GeeTest 标记，则先走 embedded 通道（:mod:`.solvers.embedded`），普通页面不会
    因此多付一次页面探针。
    """
    challenge = detect_challenge_type(html, headers, status)
    if challenge == "none":
        if not solve_embedded or not has_embedded_marker(html):
            # 没有墙、也没有页面内 widget 的迹象：一行浏览器交互都不该发生。
            return ChallengeOutcome("none", "ok")
        return await _embedded_outcome(page, budget, url=url, status=status, html=html or "")

    waiter_table: dict[ChallengeType, ChallengeWaiter] = {**DEFAULT_WAITERS, **(waiters or {})}
    solver_table: dict[ChallengeType, ChallengeSolver] = {**DEFAULT_SOLVERS, **(solvers or {})}

    waiter = waiter_table.get(challenge)
    solver = solver_table.get(challenge)
    if waiter is not None:
        # 点击链路只属于 Cloudflare：其它厂商的等待器没有可点的 widget。
        click = (
            _click_callback(page, budget)
            if click_enabled and challenge == "cloudflare-interstitial"
            else None
        )
        resolution = await waiter(page, budget, url=url, headers=headers, click=click)
    elif solver is not None:
        # 求解器不重试：它说 captcha-required 就是定论，说 ok 也交给下面的终态复核。
        click = (
            _turnstile_click_callback(page, budget)
            if click_enabled and challenge == "cloudflare-turnstile"
            else None
        )
        try:
            resolution = await solver(page, budget, url=url, headers=headers, click=click)
        except Exception as exc:  # noqa: BLE001 - 求解器异常不能冒泡到 REST
            logger.debug("%s 求解器异常，交回人工：%s", challenge, type(exc).__name__)
            return ChallengeOutcome(challenge, "captcha-required")
    else:
        page_resolution = PAGE_CAPTCHA_TYPES.get(challenge)
        if page_resolution is not None:
            return ChallengeOutcome(challenge, page_resolution)
        # 新增类型却忘了登记：不能当成通过，也不要静默空转。
        return ChallengeOutcome(challenge, "blocked", reason=f"no waiter or solver for {challenge}")

    if resolution != "ok":
        if resolution in _NEGATIVE_RESOLUTIONS:
            # 等待器/求解器可能比页面慢半拍：CF 间歇页在我们判定之后自行放行。
            return await _confirm_negative_outcome(
                page,
                url=url,
                status=status,
                challenge=challenge,
                resolution=resolution,
            )
        return ChallengeOutcome(challenge, resolution)

    # 首屏响应的 status/headers 在等待结束后已经过期（挑战通过往往伴随新的
    # 主文档响应），拿它们复核会把刚通过的页面误判成墙：
    # - 响应头里的 ``cf-mitigated`` 只在首次挑战响应上，之后不会更新，一律不传；
    # - 403/429/503 同理；2xx/3xx 仍是"文档成功"的有效证据，Anubis 复核要用。
    return await _final_outcome(page, url=url, status=status, challenge=challenge)
