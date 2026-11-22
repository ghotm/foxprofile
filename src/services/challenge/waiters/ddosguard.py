"""DDoS-Guard 等待器。

对应源实现 ``ddosGuardWait.ts``：等 ``__ddg2_`` / ``__ddg5_`` clearance，
宽限期（默认 8s）后自己重导航，最多 2 次；重导航后仍是挑战页 → ``ip-blocked``。

两个源实现细节被完整保留：
- 空文档或读不到文档**不能**当成"墙已经消失"的证据；
- 每次重导航之间至少间隔 ``renavigation_interval_ms``，避免连续刷新把 clearance
  自己打掉。
"""

from __future__ import annotations

from collections.abc import Mapping

from ..budget import Budget
from ..detect import has_ddos_guard_challenge
from ..types import Resolution
from .base import WaitPage, content_of, elapsed_ms, hostname_of, load_timeout, quietly, values_for

CLEARANCE_COOKIES = ("__ddg2_", "__ddg5_")


async def wait_ddosguard(
    page: WaitPage,
    budget: Budget,
    *,
    url: str,
    initial: Mapping[str, str] | None = None,
    poll_ms: int = 300,
    renavigation_grace_ms: int = 8000,
    renavigation_interval_ms: int = 15000,
    max_renavigations: int = 2,
) -> Resolution:
    """等 DDoS-Guard 间歇页消失；返回 ``ok`` / ``ip-blocked`` / ``timeout``。"""
    if budget.expired():
        return "timeout"

    target_url = url or getattr(page, "url", "") or ""
    host = hostname_of(target_url)
    clearance_at: int | None = None
    last_navigation_at = 0
    navigations = 0
    persistent_after_navigation = False

    while not budget.expired():
        html = await content_of(page)
        if html and not has_ddos_guard_challenge(html):
            await quietly(
                page.wait_for_load_state("load", timeout=load_timeout(budget.remaining()))
            )
            return "ok"

        try:
            cookies = await page.context.cookies()
        except Exception:
            cookies = None
        if cookies is not None:
            has_clearance = any(
                values_for(cookies, name, host, prefix=True) for name in CLEARANCE_COOKIES
            )
            if has_clearance:
                if clearance_at is None:
                    clearance_at = elapsed_ms(budget)
                now = elapsed_ms(budget)
                can_renavigate = (
                    bool(target_url)
                    and now - clearance_at >= renavigation_grace_ms
                    and now - last_navigation_at >= renavigation_interval_ms
                    and navigations < max_renavigations
                )
                if can_renavigate:
                    last_navigation_at = now
                    navigations += 1
                    await quietly(
                        page.goto(
                            target_url,
                            wait_until="domcontentloaded",
                            timeout=budget.remaining() / 1000,
                        )
                    )
                    if budget.expired():
                        return "timeout"
                    await quietly(
                        page.wait_for_load_state(
                            "networkidle", timeout=load_timeout(budget.remaining(), 15000)
                        )
                    )
                    if budget.expired():
                        return "timeout"
                    after = await content_of(page)
                    if after:
                        if not has_ddos_guard_challenge(after):
                            return "ok"
                        persistent_after_navigation = True
                    if persistent_after_navigation and navigations >= max_renavigations:
                        return "ip-blocked"

        await budget.sleep(poll_ms)

    return "ip-blocked" if persistent_after_navigation else "timeout"
