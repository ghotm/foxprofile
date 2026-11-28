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
  ``verify()``：有界等待窗口内没有可调用入口就 ``captcha-required``，不点表单控件。
- 验证通过后源还会等一次 settle（``:88-102``），避免在跳转途中返回。是否已经
  通过由调用方在后续轮询里用页面终态判断，本求解器不做。

**发现窗口**对源做了等价移植：``altcha.ts:44`` 在调 ``verify()`` 之前最多等
``min(5000ms, 剩余预算)``，间隔 250ms（``:4``）。差别只在判据——源把"元素存在"
当作发现成功，本模块要求 ``verify()`` 真的可用（custom element 升级前
``typeof widget.verify !== "function"``，源会白调一次并降级去点 checkbox）。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from src.core.logging import get_logger
from src.services.challenge.budget import Budget
from src.services.challenge.types import Resolution
from src.services.challenge.waiters.base import WaitPage, elapsed_ms, main_world, quietly

logger = get_logger("challenge.solver.altcha")

# ``altcha.ts:4``：源实现的轮询间隔。
POLL_INTERVAL_MS = 250

# ``altcha.ts:44``：调 ``verify()`` 之前最多等这么久让 widget 挂上
# （源写的是 ``min(5000, timeoutMs)``；预算更小时以预算为准）。
_DISCOVERY_MS = 5_000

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
    # getState()/verify 是自定义元素在页面世界上的方法，隔离世界取不到，必须走主世界。
    payload = await _evaluate(page, main_world(_STATE_JS))
    return payload if isinstance(payload, Mapping) else None


async def _invoke_verify(page: WaitPage) -> bool:
    """调用一次 ``verify()``；入口缺失、同步抛错或整次 evaluate 失败都返回 False。"""
    # verify() 只挂在页面世界的 widget 实例上，隔离世界看到的是 undefined。
    return await _evaluate(page, main_world(_VERIFY_JS)) is True


def _is_verified(state: Mapping[str, Any]) -> bool:
    return bool(state.get("verified"))


def _is_usable(state: Mapping[str, Any]) -> bool:
    """widget 已经能往下走：已验证，或 ``verify()`` 入口已经就绪。

    只"存在元素"不算——custom element 升级之前 ``verify`` 还没有定义
    （``altcha.ts:49-58`` 会因此直接放弃），所以发现循环要等到方法真的可用。
    """
    return _is_verified(state) or bool(state.get("canVerify"))


async def _discover(page: WaitPage, budget: Budget, interval: int) -> Mapping[str, Any] | None:
    """有界等待 widget 挂载（源 ``altcha.ts:19-34,44``：最多 5s、250ms 一次）。

    上限取 ``min(_DISCOVERY_MS, budget.remaining())``，间隔沿用 ``poll_ms``；一旦
    发现可用入口立即返回，不等满。窗口用 ``budget`` 自己的时钟计量（跟着 ``sleep``
    与探针的真实耗时走），预算耗尽也立即返回 ``None``，调用方据此区分"等满窗口仍
    没有 widget"与"没等到（预算先没了）"。
    """
    limit_ms = min(_DISCOVERY_MS, budget.remaining())
    started_ms = elapsed_ms(budget)
    while True:
        state = await _probe(page)
        if state is not None and _is_usable(state):
            return state
        if budget.expired():
            return None
        spent_ms = elapsed_ms(budget) - started_ms
        if spent_ms >= limit_ms:
            return None
        await budget.sleep(min(interval, limit_ms - spent_ms))


async def solve_altcha(page: WaitPage, budget: Budget, *, poll_ms: int = 250) -> Resolution:
    """驱动页面里的 ``altcha-widget``，返回 ``ok`` / ``captcha-required`` / ``timeout``。

    - ``ok``：widget state 为 ``verified``，或隐藏 input 的值长度 > 20；
    - ``captcha-required``：有界等待窗口（``min(5s, 预算)``）内既没看到已验证状态
      也没等到可调用的 ``verify()``，或 ``verify()`` 调用失败。这些是"人工来更快"
      的情况，窗口一到就返回，不把剩余预算空转到 ``timeout``；
    - ``timeout``：``verify()`` 已触发但预算耗尽仍没通过；发现过程中预算就先耗尽
      也同样报它（"没等到"不等于"页面没有 widget"）。预算一开始就为空时直接返回
      它，不碰页面。
    """
    if budget.expired():
        return "timeout"

    interval = max(1, int(poll_ms))
    state = await _discover(page, budget, interval)
    if state is None:
        if budget.expired():
            return "timeout"
        logger.debug("有界等待结束仍没有可用的 ALTCHA widget，交回人工")
        return "captcha-required"
    if _is_verified(state):
        return "ok"
    if not await _invoke_verify(page):
        # verify() 同步抛错，或入口在调用瞬间消失：不重试，免得烧光预算。
        logger.debug("ALTCHA verify() 调用失败，交回人工")
        return "captcha-required"

    while not budget.expired():
        state = await _probe(page)
        if state is not None and _is_verified(state):
            return "ok"
        # ``Budget.sleep`` 自己按 deadline 截断，不会越过总预算。
        await budget.sleep(interval)
    return "timeout"


__all__ = ["POLL_INTERVAL_MS", "solve_altcha"]
