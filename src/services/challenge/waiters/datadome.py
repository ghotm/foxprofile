"""DataDome Device Check 等待器。

对应源实现 ``datadomeWait.ts``。Device Check 会在页面里跑 ``i.js``，上报
telemetry 后带着新的 ``datadome`` cookie 跳回受保护资源；拦截页本身也带
``datadome`` cookie，所以**只有值变化**才算通过。

两种终态会立刻返回，不再空转：
- ``get_datadome_action`` 判为 ``captcha``（交互式滑块）→ ``captcha-required``；
- 判为 ``blocked``（``t=bv`` 硬封）→ ``ip-blocked``。
"""

from __future__ import annotations

from collections.abc import Mapping

from ..budget import Budget
from ..detect import get_datadome_action
from ..types import Resolution
from .base import (
    WaitPage,
    changed_from,
    content_of,
    elapsed_ms,
    hostname_of,
    load_timeout,
    quietly,
    values_for,
)


async def _snapshot_cookie(page: WaitPage, host: str) -> dict[str, str]:
    try:
        cookies = await page.context.cookies()
    except Exception:
        return {}
    for _, value in values_for(cookies, "datadome", host):
        return {"datadome": value}
    return {}


async def wait_datadome(
    page: WaitPage,
    budget: Budget,
    *,
    url: str,
    initial: Mapping[str, str] | None = None,
    poll_ms: int = 300,
    stable_polls: int = 2,
    redirect_grace_ms: int = 3000,
) -> Resolution:
    """等 DataDome Device Check 通过；返回 ``ok`` / ``ip-blocked`` / ``captcha-required`` / ``timeout``。"""
    if budget.expired():
        return "timeout"

    target_url = url or getattr(page, "url", "") or ""
    host = hostname_of(target_url)
    baseline = dict(initial) if initial is not None else await _snapshot_cookie(page, host)

    clear_polls = 0
    cookie_at: int | None = None
    renavigated = False

    while not budget.expired():
        html = await content_of(page)
        action = get_datadome_action(html)
        if action == "captcha":
            return "captcha-required"
        if action == "blocked":
            return "ip-blocked"

        challenged = not html or action is not None
        clear_polls = 0 if challenged else clear_polls + 1

        try:
            cookies = await page.context.cookies()
        except Exception:
            cookies = []
        has_new_cookie = changed_from(cookies, "datadome", host, baseline)

        if has_new_cookie:
            if cookie_at is None:
                cookie_at = elapsed_ms(budget)
            if clear_polls >= stable_polls:
                await quietly(
                    page.wait_for_load_state("load", timeout=load_timeout(budget.remaining()))
                )
                return "ok"
            if (
                target_url
                and not renavigated
                and elapsed_ms(budget) - cookie_at >= redirect_grace_ms
            ):
                renavigated = True
                await quietly(
                    page.goto(
                        target_url,
                        wait_until="domcontentloaded",
                        timeout=budget.remaining() / 1000,
                    )
                )

        await budget.sleep(poll_ms)

    return "ip-blocked" if cookie_at is not None else "timeout"
