"""ALTCHA widget 的触发式求解器（移植自 ``trawl/packages/tiers/src/solvers/altcha.ts``）。

**只触发，不写回。** 源浏览器路径只做两件事：轮询成功判据（``:6-17``）与调用一次
widget 的 ``verify()``（``:47-58``），挑战的获取、求解与 payload 写回全由 widget
自己的 JS 完成。本模块照做——从不设置 ``input.value``，那会和 widget 的内部状态
打架。

成功判据与源逐条一致（``altcha.ts:6-17``）：

1. 隐藏 input 的值长度 > 20。源里的精确选择器是 ``input[name="altcha"]``
   （``:9``）；widget 的 ``name`` 属性可以改名（``powCaptchaPlan.ts:62`` 读的就是
   ``widget.getAttribute("name")``），所以这里按前缀 ``input[name^="altcha"]``
   放宽，覆盖 ``altcha-payload`` 一类的变体。
2. 否则看 widget 的 state：``getState()`` 优先，缺失时退回 ``state`` /
   ``data-state`` 属性（``:12-14``），小写比较等于 ``verified``。

以下是从源里**有意省略**的部分：

- 没有 ``verify()`` 时源会去点 legacy checkbox（``:62-84``）。本模块按任务契约只走
  ``verify()``：没有可调用入口立刻 ``captcha-required``，不烧预算、不点表单控件。
- 验证通过后源还会等一次 settle（``:88-102``），避免在跳转途中返回。是否已经
  通过由调用方在后续轮询里用页面终态判断，本求解器不做。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from src.core.logging import get_logger
from src.services.challenge.budget import Budget
from src.services.challenge.types import Resolution
from src.services.challenge.waiters.base import WaitPage, quietly

logger = get_logger("challenge.solver.altcha")

# ``altcha.ts:4``：源实现的轮询间隔。
POLL_INTERVAL_MS = 250

# ``altcha.ts:6-17`` 的判据，一次 evaluate 同时读 input 与 widget state。
_STATE_JS = """
() => {
  /* foxprofile:challenge:altcha-state */
  const input = document.querySelector('input[name^="altcha"]');
  const widget = document.querySelector("altcha-widget");
  const value = input instanceof HTMLInputElement && typeof input.value === "string" ? input.value : "";
  let state = null;
  try {
    state = widget && typeof widget.getState === "function" ? widget.getState() : null;
  } catch (e) {
    state = null;
  }
  if (state === null || state === undefined) {
    state = widget ? widget.getAttribute("state") || widget.getAttribute("data-state") : null;
  }
  return {
    present: Boolean(widget || input),
    verified: value.length > 20 || (typeof state === "string" && state.toLowerCase() === "verified"),
    canVerify: Boolean(widget && typeof widget.verify === "function"),
  };
}
"""

# ``altcha.ts:47-58``：不 await 可能很长的 PoW promise，异步拒绝就地吞掉。
_VERIFY_JS = """
() => {
  /* foxprofile:challenge:altcha-verify */
  const widget = document.querySelector("altcha-widget");
  if (!widget || typeof widget.verify !== "function") return false;
  try {
    const result = widget.verify();
    if (result && typeof result.catch === "function") void result.catch(() => {});
    return true;
  } catch (e) {
    return false;
  }
}
"""


async def _evaluate(page: WaitPage, script: str) -> object | None:
    """``page.evaluate`` 的安静版本：导航/脚本异常一律当作 ``None``。"""
    box: list[object] = []

    async def probe() -> None:
        box.append(await page.evaluate(script))

    await quietly(probe())
    return box[0] if box else None


async def _probe(page: WaitPage) -> Mapping[str, Any] | None:
    """读一次 widget 状态；页面读不到或返回畸形时给 ``None``。"""
    payload = await _evaluate(page, _STATE_JS)
    return payload if isinstance(payload, Mapping) else None


async def _invoke_verify(page: WaitPage) -> bool:
    """调用一次 ``verify()``；入口缺失、同步抛错或整次 evaluate 失败都返回 False。"""
    return await _evaluate(page, _VERIFY_JS) is True


def _is_verified(state: Mapping[str, Any]) -> bool:
    return bool(state.get("verified"))


async def solve_altcha(page: WaitPage, budget: Budget, *, poll_ms: int = 250) -> Resolution:
    """驱动页面里的 ``altcha-widget``，返回 ``ok`` / ``captcha-required`` / ``timeout``。

    - ``ok``：widget state 为 ``verified``，或隐藏 input 的值长度 > 20；
    - ``captcha-required``：页面没有 widget（或只有 input 没有可调用入口），以及
      ``verify()`` 入口存在但调用失败。这些都是"人工来更快"的情况，立即返回，
      不消耗剩余预算；
    - ``timeout``：``verify()`` 已触发但预算耗尽仍没通过（预算一开始就为空时也
      直接返回它，不碰页面）。
    """
    if budget.expired():
        return "timeout"

    state = await _probe(page)
    if state is None or not state.get("present"):
        logger.debug("没有 ALTCHA widget，交回人工")
        return "captcha-required"
    if _is_verified(state):
        return "ok"
    if not state.get("canVerify"):
        logger.debug("ALTCHA widget 没有可调用的 verify()，交回人工")
        return "captcha-required"
    if not await _invoke_verify(page):
        # verify() 同步抛错，或入口在调用瞬间消失：不重试，免得烧光预算。
        logger.debug("ALTCHA verify() 调用失败，交回人工")
        return "captcha-required"

    interval = max(1, int(poll_ms))
    while not budget.expired():
        state = await _probe(page)
        if state is not None and _is_verified(state):
            return "ok"
        # ``Budget.sleep`` 自己按 deadline 截断，不会越过总预算。
        await budget.sleep(interval)
    return "timeout"


__all__ = ["POLL_INTERVAL_MS", "solve_altcha"]
