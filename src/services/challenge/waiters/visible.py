"""可见元素轮询：等某个 selector 真正显示出来。

源实现是 ``page.waitForSelector(selector, {state: "visible"})`` 与定时器 race，
上限 10s。这里换成"轮询 ``locator.first.is_visible()``"，因为 foxprofile 的
runner 侧对 locator 的可用性更稳（Firefox + Fission 下 waitForSelector 在
跨进程 frame 里偶发不触发），行为等价但可被 fake 完整覆盖。
"""

from __future__ import annotations

from ..budget import Budget
from .base import WaitPage

MAX_WAIT_MS = 10_000


async def wait_visible(
    page: WaitPage,
    selector: str,
    budget: Budget,
    *,
    poll_ms: int = 100,
    max_wait_ms: int = MAX_WAIT_MS,
) -> bool:
    """在预算与 ``max_wait_ms`` 双重上限内等 selector 可见；超时或选择器非法都返回 False。"""
    started = budget.remaining()
    limit = min(max_wait_ms, started)
    if limit <= 0:
        return False
    try:
        locator = page.locator(selector).first
    except Exception:  # 非法选择器由 Playwright 抛，这里视为"等不到"
        return False
    spent = 0
    while spent < limit and budget.remaining() > 0:
        try:
            if await locator.is_visible():
                return True
        except Exception:  # 页面正在导航、元素已被移除等
            pass
        spent = started - budget.remaining()
        if spent >= limit:
            break
        await budget.sleep(min(poll_ms, limit - spent))
    return False
