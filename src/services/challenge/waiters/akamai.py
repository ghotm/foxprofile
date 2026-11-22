"""Akamai Bot Manager 等待器。

对应源实现 ``akamaiWait.ts``。判定核心是 ``_abck`` cookie 的第二段：
``-1`` 表示还在挑战/被标记状态，其它值才代表通过了 sensor 校验。
拿到合格 ``_abck`` 后若页面仍停在间歇页，宽限期后自己导航一次，
仍然挑战 → ``ip-blocked``。

**本任务不含**源实现里的 ``pressAndHold`` 与 ``wanderMouse``（鼠标行为模拟），
它们属于页面交互层，随 M3 的启动层实验一起做。
"""

from __future__ import annotations

from collections.abc import Mapping

from ..budget import Budget
from ..detect import has_akamai_challenge
from ..types import Resolution
from .base import WaitPage, content_of, elapsed_ms, hostname_of, load_timeout, quietly, values_for


async def wait_akamai(
    page: WaitPage,
    budget: Budget,
    *,
    url: str,
    initial: Mapping[str, str] | None = None,
    poll_ms: int = 600,
    boot_grace_ms: int = 1500,
    nav_grace_ms: int = 6000,
) -> Resolution:
    """等 Akamai 间歇页消失；返回 ``ok`` / ``ip-blocked`` / ``timeout``。"""
    if budget.expired():
        return "timeout"

    target_url = url or getattr(page, "url", "") or ""
    host = hostname_of(target_url)

    early = await content_of(page)
    if early and not has_akamai_challenge(early):
        await quietly(
            page.wait_for_load_state("networkidle", timeout=load_timeout(budget.remaining()))
        )
        return "ok"
    if budget.expired():
        return "timeout"

    # 让 Akamai 的 sensor 脚本先跑一会儿，避免在它生成 cookie 前就判失败。
    await budget.sleep(min(boot_grace_ms, budget.remaining()))

    abck_at: int | None = None
    navigated = False
    while not budget.expired():
        html = await content_of(page)
        if html and not has_akamai_challenge(html):
            await quietly(
                page.wait_for_load_state("load", timeout=load_timeout(budget.remaining()))
            )
            return "ok"

        try:
            cookies = await page.context.cookies()
        except Exception:
            cookies = []
        abck = _valid_abck(cookies, host)

        if abck:
            if abck_at is None:
                abck_at = elapsed_ms(budget)
            elif target_url and not navigated and elapsed_ms(budget) - abck_at > nav_grace_ms:
                navigated = True
                await quietly(
                    page.goto(
                        target_url,
                        wait_until="domcontentloaded",
                        timeout=min(15000, budget.remaining()) / 1000,
                    )
                )
                await quietly(
                    page.wait_for_load_state(
                        "networkidle", timeout=load_timeout(budget.remaining(), 8000)
                    )
                )
                resolved = await content_of(page)
                return "ok" if resolved and not has_akamai_challenge(resolved) else "ip-blocked"

        await budget.sleep(poll_ms)

    return "timeout"


def _valid_abck(cookies: list[dict[str, object]], host: str) -> bool:
    """``_abck`` 的第二段不是 ``-1`` 才算通过。"""
    for _, value in values_for(cookies, "_abck", host):
        parts = value.split("~")
        if len(parts) > 1 and parts[1] != "-1":
            return True
    return False
