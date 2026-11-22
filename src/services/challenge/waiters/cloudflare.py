"""Cloudflare 间歇页（interstitial）等待器。

对应源实现 ``challengeWait.ts:waitForChallengeResolution``，但**不含点击链路**
（shadow DOM / frame / 坐标 / 键盘四段式属于 M3）：
这里只做"看页面是否还是挑战页"，等 CF 自己的 JS 把 clearance 发下来。

判定与源实现一致：
- 标题命中 ``just a moment`` 一类、URL 在 ``/cdn-cgi/challenge*`` 上、或
  ``is_cloudflare_page("", headers)`` 命中响应头，都算 active；
- 连续 ``stable_polls`` 次"非 active 且 html 非空"才算通过（单次观测可能只是
  导航中的瞬时正常标题）；
- URL 是 CF 错误页（``/cdn-cgi/error/``、``error=1020``、``error=1015``）→
  ``ip-blocked``；
- 见到 ``cf_clearance`` 但页面还没跳走 → 宽限期后自己 goto 原 URL 一次，
  第二次仍是挑战页 → ``ip-blocked``；
- 预算耗尽时一律 ``timeout``（``blocked`` 只留给确定性拒绝语义）。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping

from ..budget import Budget
from ..detect import (
    is_cloudflare_challenge_title,
    is_cloudflare_error_url,
    is_cloudflare_page,
)
from ..types import Resolution
from .base import WaitPage, elapsed_ms, hostname_of, load_timeout, quietly, values_for

# 标题信号必须整串命中（``is_cloudflare_challenge_title`` 的 fullmatch 语义）；
# 子串匹配会把 "My blog: just a moment of silence" 这类普通页面误判成挑战页。
_CF_CHALLENGE_URL = re.compile(r"/cdn-cgi/challenge-platform|/cdn-cgi/challenge/", re.IGNORECASE)


async def wait_cloudflare(
    page: WaitPage,
    budget: Budget,
    *,
    url: str,
    headers_fn: Callable[[], Mapping[str, str]] | None = None,
    initial: Mapping[str, str] | None = None,
    poll_ms: int = 300,
    stable_polls: int = 2,
    clearance_grace_ms: int = 5000,
) -> Resolution:
    """等 Cloudflare 挑战消失；返回 ``ok`` / ``ip-blocked`` / ``timeout``。"""
    if budget.expired():
        return "timeout"

    target_url = url or getattr(page, "url", "") or ""
    host = hostname_of(target_url)
    get_headers = headers_fn or (lambda: {})
    challenge_seen = False
    inactive = 0
    clearance_at: float | None = None
    clearance_value: str | None = None
    recovery_attempted = False

    while not budget.expired():
        try:
            title = await page.title()
        except Exception:  # 导航中
            title = ""
        current = getattr(page, "url", "") or ""
        headers = dict(get_headers() or {})

        if is_cloudflare_error_url(current):
            return "ip-blocked"

        active_signal = (
            is_cloudflare_challenge_title(title or "")
            or bool(_CF_CHALLENGE_URL.search(current))
            or is_cloudflare_page("", headers)
        )
        try:
            html = "" if active_signal else await page.content()
        except Exception:
            html = ""
        active = active_signal or is_cloudflare_page(html, headers)

        if not active and html.strip():
            inactive += 1
        else:
            if active:
                challenge_seen = True
            inactive = 0

        if inactive >= stable_polls:
            await quietly(
                page.wait_for_load_state("load", timeout=load_timeout(budget.remaining()))
            )
            return "ok"

        if active and challenge_seen:
            try:
                cookies = await page.context.cookies()
            except Exception:
                cookies = []
            values = values_for(cookies, "cf_clearance", host)
            if values:
                _, value = values[0]
                if clearance_at is None or clearance_value != value:
                    clearance_at = elapsed_ms(budget)
                    clearance_value = value
                elif (
                    target_url
                    and not recovery_attempted
                    and elapsed_ms(budget) - clearance_at >= clearance_grace_ms
                ):
                    recovery_attempted = True
                    await quietly(
                        page.goto(
                            target_url,
                            wait_until="domcontentloaded",
                            timeout=min(15000, budget.remaining()) / 1000,
                        )
                    )
                    clearance_at = elapsed_ms(budget)
                    await budget.sleep(poll_ms)
                    continue
                elif (
                    target_url
                    and recovery_attempted
                    and elapsed_ms(budget) - clearance_at >= clearance_grace_ms
                ):
                    # 带 clearance 重导航后仍是挑战页：站点没接受这次求解。
                    return "ip-blocked"

        await budget.sleep(poll_ms)

    # 预算耗尽一律 ``timeout``（与源实现一致）：``blocked`` 只留给"确定性拒绝"
    # 这类语义，不能因为慢求解就报封禁。
    return "timeout"
