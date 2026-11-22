"""Imperva / Incapsula sensor-cookie 等待器。

Imperva 的 ``reese84``（现用）或 ``___utmvc``（旧版）由页面内混淆 JS 生成：
真实浏览器跑真实 JS 就会拿到，不需要挑战专用逻辑，等待器只负责等 cookie 与
随后的跳转。对应源实现 ``impervaWait.ts``。

已知风险（源实现同样声明）：Imperva 还会叠 TLS/JA3 与行为检测，拿到 cookie
不等于一定放行。
"""

from __future__ import annotations

from collections.abc import Mapping

from ..budget import Budget
from ..detect import has_imperva_challenge
from ..types import Resolution
from .base import WaitPage, content_of, elapsed_ms, hostname_of, load_timeout, quietly, values_for

SENSOR_COOKIES = ("reese84", "___utmvc")


async def wait_imperva(
    page: WaitPage,
    budget: Budget,
    *,
    url: str,
    initial: Mapping[str, str] | None = None,
    poll_ms: int = 300,
    sensor_grace_ms: int = 5000,
) -> Resolution:
    """等 Imperva 挑战消失；返回 ``ok`` / ``ip-blocked`` / ``blocked`` / ``timeout``。"""
    if budget.expired():
        return "timeout"

    target_url = url or getattr(page, "url", "") or ""
    host = hostname_of(target_url)
    saw_html = False

    early = await content_of(page)
    if early.strip():
        saw_html = True
        if not has_imperva_challenge(early):
            await quietly(
                page.wait_for_load_state("networkidle", timeout=load_timeout(budget.remaining()))
            )
            return "ok"

    # 给 Imperva 的 sensor JS 一点启动时间再开始轮询。
    await budget.sleep(min(1000, budget.remaining()))

    sensor_at: int | None = None
    while not budget.expired():
        html = await content_of(page)
        saw_html = saw_html or bool(html.strip())
        if html.strip() and not has_imperva_challenge(html):
            await quietly(
                page.wait_for_load_state("load", timeout=load_timeout(budget.remaining()))
            )
            return "ok"

        try:
            cookies = await page.context.cookies()
        except Exception:
            cookies = []
        has_sensor = any(values_for(cookies, name, host) for name in SENSOR_COOKIES)

        if has_sensor:
            if sensor_at is None:
                sensor_at = elapsed_ms(budget)
            elif target_url and elapsed_ms(budget) - sensor_at > sensor_grace_ms:
                # sensor cookie 已下发但页面没自己跳走：亲手导航一次再判定。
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
                after = await content_of(page)
                if not after.strip() or has_imperva_challenge(after):
                    return "ip-blocked"
                return "ok"

        await budget.sleep(poll_ms)

    # 从没见过任何文档内容，说明页面根本没起来，按"仍被挡"上报。
    return "blocked" if not saw_html else "timeout"
