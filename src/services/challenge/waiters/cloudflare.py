"""Cloudflare 间歇页（interstitial）等待器。

对应源实现 ``challengeWait.ts:waitForChallengeResolution``。本模块**不含点击链路**
（shadow DOM / frame / 坐标 / 键盘四段在 ``cloudflare_click.py``）：
这里只做"看页面是否还是挑战页"，等 CF 自己的 JS 把 clearance 发下来。调用方可以
通过 ``click`` 回调把点击链路挂进来，等待器只在"判定仍挑战"时按间隔驱动它。

判定与源实现一致：
- 标题命中 ``just a moment`` 一类、URL 在 ``/cdn-cgi/challenge*`` 上、或
  ``is_cloudflare_page("", headers)`` 命中响应头，都算 active；
- 连续 ``stable_polls`` 次"非 active 且 html 非空"才算通过（单次观测可能只是
  导航中的瞬时正常标题）；
- URL 是 CF 错误页（``/cdn-cgi/error/``、``error=1020``、``error=1015``）→
  ``ip-blocked``；
- 见到 ``cf_clearance`` 但页面还没跳走 → 宽限期后自己 goto 原 URL 一次，之后
  继续观察（CF 间歇页可能过几帧才自行放行）；
- 预算耗尽时通常 ``timeout``；只有"已带 clearance 重导航过且页面仍是挑战"才
  ``ip-blocked``（``blocked`` 只留给确定性拒绝语义）。
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping

from src.core.logging import get_logger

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

logger = get_logger("challenge.cloudflare")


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
    click: Callable[[], Awaitable[object]] | None = None,
    click_interval_ms: int = 3000,
) -> Resolution:
    """等 Cloudflare 挑战消失；返回 ``ok`` / ``ip-blocked`` / ``timeout``。

    ``click`` 是可选的点击回调（通常包装 ``click_cloudflare``）：只在当前判定仍是
    挑战页时驱动，首次活跃观测立即尝试一次，之后每 ``click_interval_ms`` 一次；
    回调的返回值/异常只进 debug 日志，不参与 ``Resolution`` 判定。

    带 ``cf_clearance`` 重导航后不会立刻判 ``ip-blocked``：继续轮询到预算耗尽，
    届时页面仍是挑战才报 ``ip-blocked``；没有 clearance 证据时只报 ``timeout``。

    边界说明：``click_interval_ms`` 应大于 0；传 ``0`` 或负数等于取消节流（每个
    活跃轮次都点一次）。源实现会在出现新的挑战帧时重置点击计时，这里没有移植
    （需要 ``page.frames``），默认 3 秒节流下差异可忽略。
    """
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
    last_active = False
    # 源实现的 ``lastClickAttempt`` 初值为 0，而时钟是 epoch 毫秒，因此首次活跃
    # 观测就会尝试；这里用负间隔复刻同样的"首轮立即点一次"。
    last_click = -click_interval_ms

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
        last_active = active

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

        # 只在"仍判定为挑战中"时驱动点击，并按 ``click_interval_ms`` 节流；
        # 点击链路只负责"点一下"，通过与否仍由上面的终态证据判定。
        if click is not None and active and not budget.expired():
            now = elapsed_ms(budget)
            if now - last_click >= click_interval_ms:
                last_click = now
                try:
                    segment = await click()
                except Exception as exc:  # 点击链路异常不能拖垮等待器
                    logger.debug("cloudflare click attempt failed: %s", type(exc).__name__)
                else:
                    logger.debug("cloudflare click attempt: %s", segment)

        await budget.sleep(poll_ms)

    # 预算耗尽：带 clearance 重导航后仍是挑战页，才算"站点没接受这次求解"；
    # 其余情况一律 ``timeout``（``blocked`` 只留给"确定性拒绝"这类语义）。
    if recovery_attempted and last_active:
        return "ip-blocked"
    return "timeout"
