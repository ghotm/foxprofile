"""AWS WAF token 等待器。

对应源实现 ``awsWafWait.ts``。通过判定是"``aws-waf-token`` 出现新值" +
"连续 ``stable_polls`` 次非挑战页"，因为拦截页本身也会下发一个 token。
页面里有 CAPTCHA 形态（``has_aws_waf_captcha``）时直接报 ``captcha-required``：
那是音频/图像题，属于后续批次的 solver，等待器不该一直空转。
"""

from __future__ import annotations

from collections.abc import Mapping

from ..budget import Budget
from ..detect import has_aws_waf_captcha, has_aws_waf_challenge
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


async def _snapshot_token(page: WaitPage, host: str) -> dict[str, str]:
    """把当前 host 上的 ``aws-waf-token`` 记下来，作为"是否有新值"的基线。"""
    try:
        cookies = await page.context.cookies()
    except Exception:
        return {}
    for _, value in values_for(cookies, "aws-waf-token", host):
        return {"aws-waf-token": value}
    return {}


async def wait_awswaf(
    page: WaitPage,
    budget: Budget,
    *,
    url: str,
    initial: Mapping[str, str] | None = None,
    poll_ms: int = 300,
    stable_polls: int = 2,
    redirect_grace_ms: int = 3000,
) -> Resolution:
    """等 AWS WAF token 挑战通过；返回 ``ok`` / ``ip-blocked`` / ``captcha-required`` / ``timeout``。"""
    if budget.expired():
        return "timeout"

    target_url = url or getattr(page, "url", "") or ""
    host = hostname_of(target_url)
    baseline = dict(initial) if initial is not None else await _snapshot_token(page, host)

    clear_polls = 0
    token_at: int | None = None
    renavigated = False

    while not budget.expired():
        html = await content_of(page)
        if has_aws_waf_captcha(html):
            return "captcha-required"

        challenged = not html or has_aws_waf_challenge(html)
        clear_polls = 0 if challenged else clear_polls + 1

        try:
            cookies = await page.context.cookies()
        except Exception:
            cookies = []
        has_new_token = changed_from(cookies, "aws-waf-token", host, baseline)

        if has_new_token:
            if token_at is None:
                token_at = elapsed_ms(budget)
            if clear_polls >= stable_polls:
                await quietly(
                    page.wait_for_load_state("load", timeout=load_timeout(budget.remaining()))
                )
                return "ok"
            if (
                target_url
                and not renavigated
                and elapsed_ms(budget) - token_at >= redirect_grace_ms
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

    return "ip-blocked" if token_at is not None else "timeout"
