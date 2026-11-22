"""Anubis 等待器。

Anubis 的 PoW 是**页面自己的 JS** 算的（浏览器执行即可），所以这里不求解、
不重载，只等它自己算完并跳到目标页。对应源实现 ``anubisWait.ts``。

通过判定与源实现一致：连续两次采样 URL 相同、且页面已不是 Anubis 验证页、
且已经能看到目标内容。``about:neterror`` / ``about:certerror`` 与 DENY 页
（``state="blocked"``，含 ``reject.webp``）都立即视为 ``blocked`` 终态。
"""

from __future__ import annotations

from ..anubis import anubis_page_state
from ..browser_wall import has_anubis_destination_content, is_anubis_verification_url
from ..budget import Budget
from ..detect import has_anubis_challenge
from ..types import Resolution
from .base import WaitPage, content_of

_CERT_ERROR_PREFIXES = ("about:neterror", "about:certerror")


async def wait_anubis(
    page: WaitPage,
    budget: Budget,
    *,
    url: str = "",
    poll_ms: int = 300,
) -> Resolution:
    """等 Anubis 的页面内 PoW 完成；返回 ``ok`` / ``blocked`` / ``timeout``。"""
    if budget.expired():
        return "timeout"

    clear_url: str | None = None
    while not budget.expired():
        current = getattr(page, "url", "") or ""
        if current.startswith(_CERT_ERROR_PREFIXES):
            return "blocked"

        html = await content_of(page)
        if anubis_page_state(html) == "blocked":
            # DENY 页（version + reject.webp）是终态，与源实现的 sample.state 一致。
            return "blocked"
        settled = (
            bool(html.strip())
            and not has_anubis_challenge(html)
            and has_anubis_destination_content(html)
            and not is_anubis_verification_url(current)
        )
        if settled:
            if current == clear_url:
                return "ok"
            clear_url = current
        else:
            clear_url = None

        await budget.sleep(poll_ms)

    return "timeout"
