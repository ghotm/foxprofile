"""挑战层共享的浏览器抽象、主世界脚本前缀与轮询小工具。

这里只声明等待器真正用到的那几个 Playwright 能力，测试用 fake 实现即可；
真正的 ``Page`` 对象由 runner 侧传入（M3 接线）。刻意不 import ``playwright``：
等待器是纯异步逻辑，浏览器类型只出现在 ``TYPE_CHECKING`` 里。
"""

from __future__ import annotations

import contextlib
from collections.abc import Awaitable, Iterable, Mapping
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import urlsplit

from ..budget import Budget

if TYPE_CHECKING:  # pragma: no cover - 仅用于类型检查
    from playwright.async_api import Page

    WaitPage = Page
else:  # 运行时用 Protocol 描述，避免把 playwright 拖进纯逻辑模块
    WaitPage = Any


class CookieJar(Protocol):
    """``page.context`` 上等待器会用到的那一个方法。"""

    async def cookies(self) -> list[dict[str, object]]: ...


# Camoufox 选择主世界的脚本前缀；启动侧开了 ``main_world_eval`` 才生效。
MAIN_WORLD_PREFIX = "mw:"


def main_world(script: str) -> str:
    """给脚本加主世界前缀，让它在页面世界而不是隔离世界求值。

    Camoufox 的 ``page.evaluate`` 默认跑在隔离世界：页面自己的全局变量、自定义
    元素的构造器与原型方法在那里都看不到（``altcha-widget.verify`` 会是
    ``undefined``，``el.tokenValue`` 也是空）。需要读页面 JS 对象时必须走主世界，
    Camoufox 用 ``mw:`` 前缀选择它；前提是启动配置开了 ``main_world_eval``（只设
    ``allowMainWorld`` 能力位）。能力位没开时前缀不会让情况变坏：脚本照旧取不到
    对象，与不加前缀的行为一致。纯 DOM 读取不必加——隔离世界同样能读 DOM。
    """
    return MAIN_WORLD_PREFIX + script


def hostname_of(url: str | None) -> str:
    """从 URL 取 hostname；空串、相对路径、畸形 URL 一律返回空串。"""
    if not url:
        return ""
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


def elapsed_ms(budget: Budget) -> int:
    """已消耗的时间（毫秒），由 ``total_ms - remaining()`` 推出，跟随注入的 clock。"""
    return max(0, budget.total_ms - budget.remaining())


def load_timeout(budget_ms: int, cap_ms: int = 5000) -> float:
    """``wait_for_load_state`` 的超时（秒）：不超过剩余预算，也不超过上限。"""
    return max(1, min(cap_ms, budget_ms)) / 1000


def cookie_domain_matches(host: str, cookie_domain: str) -> bool:
    """等待器版的域名匹配：去前导点后按点边界比较。

    与 ``cookies.domain_matches`` 的区别是这里把无前导点也视为域名后缀，
    因为 Playwright 返回的 domain 不带点（``example.com``）时，源实现同样
    按 ``host === domain || host.endsWith('.' + domain)`` 处理。
    """
    domain = cookie_domain.lstrip(".").lower()
    host = host.lower()
    if not domain or not host:
        return False
    return host == domain or host.endswith("." + domain)


def values_for(
    cookies: Iterable[Mapping[str, object]],
    name: str,
    host: str,
    *,
    prefix: bool = False,
) -> list[tuple[str, str]]:
    """筛出目标 host 上同名 cookie 的 ``(domain, value)`` 列表。

    ``prefix=True`` 时按名字前缀匹配（源实现的 ``/^__ddg[25]_/`` 正则），
    默认仍是精确匹配，其他等待器的行为不变。
    """
    found: list[tuple[str, str]] = []
    for cookie in cookies:
        if not isinstance(cookie, Mapping):
            continue
        cookie_name = cookie.get("name")
        if not isinstance(cookie_name, str) or not cookie_name:
            continue
        matched = cookie_name.startswith(name) if prefix else cookie_name == name
        if not matched:
            continue
        value = cookie.get("value")
        domain = cookie.get("domain")
        if not isinstance(value, str) or not isinstance(domain, str):
            continue
        if cookie_domain_matches(host, domain):
            found.append((domain, value))
    return found


def changed_from(
    cookies: Iterable[Mapping[str, object]],
    name: str,
    host: str,
    initial: Mapping[str, str] | None,
) -> bool:
    """目标 host 上是否出现了快照之外的同名 cookie 值。

    拦截页本身也会下发同名 cookie（AWS WAF / DataDome 都是），所以"存在"
    不能作为通过证据，只有"值变了"才算。
    """
    baseline = initial or {}
    return any(baseline.get(name) != value for _, value in values_for(cookies, name, host))


async def content_of(page: WaitPage) -> str:
    """读 ``page.content()``；导航中抛异常时当作空文档。"""
    try:
        return await page.content()
    except Exception:
        return ""


async def quietly(awaitable: Awaitable[object]) -> None:
    """执行等待类调用并吞掉超时/导航异常（源实现处处 ``.catch(() => {})``）。"""
    with contextlib.suppress(Exception):
        await awaitable
