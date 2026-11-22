"""挑战等待器开始前的 cookie 快照。

源实现 ``trawl/packages/tiers/src/utils/cookies.ts:85-103`` 只记录
``aws-waf-token`` / ``datadome`` 的 ``domain:value``，因为这两家厂商在**拦截页**
上也会下发同名 cookie：等待器找到 cookie 不代表通过，必须找到"之前没有的值"。
Python 版本把它统一成 ``name -> value`` 的字典，等待器自己做前后对比。

Playwright 的 ``context.cookies()`` 会同时返回同一名字、不同 domain 的 cookie。
快照必须留下当前 host 真正会发送的那一个，否则等待器会拿别的域名的旧值做比较。
``domain_matches`` 是这段判定的唯一入口：前导点、子域、后缀伪装都在这里处理。
"""

from __future__ import annotations

from typing import Protocol
from urllib.parse import urlsplit


class CookieContext(Protocol):
    """只依赖 ``cookies()``，测试可用 fake 实现。"""

    async def cookies(self) -> list[dict[str, object]]: ...


class CookiePage(Protocol):
    url: str
    context: CookieContext


def domain_matches(host: str, cookie_domain: str) -> bool:
    """``host`` 会不会收到域为 ``cookie_domain`` 的 cookie。

    规则照浏览器的 Domain 语义：

    - 前导点表示父域共享：``.example.com`` 匹配 ``example.com`` 与任意子域；
    - 无前导点表示 host-only：只匹配完全相同的 host，不发给子域；
    - 后缀比较必须落在点边界上，``badexample.com`` 不匹配 ``.example.com``。
    """
    if not host or not cookie_domain:
        return False
    normalized_host = host.strip().rstrip(".").lower()
    domain = cookie_domain.strip().lower()
    if not normalized_host or not domain:
        return False
    # 单个点与连续点都是非法 domain，直接判否，避免退化成空后缀匹配。
    if domain == "." or domain.startswith(".."):
        return False
    if domain.startswith("."):
        base = domain[1:]
        if not base:
            return False
        return normalized_host == base or normalized_host.endswith("." + base)
    return normalized_host == domain


def _page_host(url: str | None) -> str:
    """从页面 URL 取 hostname；空串、相对路径、畸形 URL 都返回空串。"""
    if not url:
        return ""
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


async def snapshot_cookies(page: CookiePage) -> dict[str, str]:
    """把当前 context 的 cookie 收敛成 ``name -> value``。

    同名多 domain 时优先取与页面 host 匹配的那个；一个都不匹配时保留最先出现的
    值——等待器仍需要一个初始基准，凭空丢掉只会让它误判"cookie 出现了"。
    畸形条目（缺 name/value、非 dict、非字符串）跳过，不抛异常。
    """
    raw = await page.context.cookies()
    host = _page_host(page.url)
    chosen: dict[str, str] = {}
    matched: set[str] = set()
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        value = entry.get("value")
        if not isinstance(name, str) or not name or not isinstance(value, str):
            continue
        if name in matched:
            continue
        domain = entry.get("domain")
        if not isinstance(domain, str):
            domain = ""
        if name in chosen:
            if domain_matches(host, domain):
                chosen[name] = value
                matched.add(name)
            continue
        chosen[name] = value
        if domain_matches(host, domain):
            matched.add(name)
    return chosen
