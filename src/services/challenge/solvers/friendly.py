"""Friendly Captcha widget 的触发式求解器（移植自 ``trawl/packages/tiers/src/solvers/friendlyCaptcha.ts``）。

**只触发，不写回。** 源的两条活页面路径都不写 DOM：

- v2（``:65-84``）：对挂载节点调一次 ``mount.frcWidget.start()``，然后轮询
  ``getState()`` / 隐藏 input；
- v1（``:100-110``）：只点 ``.frc-captcha .frc-button``，由 widget 自己的 JS 在
  Web Worker 里求解并写回隐藏 input。

写回只出现在另一条**离线表单**路径 ``powCaptchaPlan.ts:103-110``：本地解完之后把
值塞进 POST body。活页面里没有对应物，所以本模块本地算出的 v1 解不注入 input
（那段计算是能力门禁 + 协议完整性核对，见 :func:`_drive_v1`）。

成功判据与源逐条一致（``friendlyCaptcha.ts:10-29``）：

1. 隐藏 input（``frc-captcha-solution`` / ``frc-captcha-response``）的值长度 > 20，
   且不以 ``.`` 开头（``.UNACTIVATED`` / ``.UNINITIALIZED`` 是未激活哨兵值）；
2. 否则 ``frcWidget.getState() === "completed"``，且 ``getResponse()`` 同样合格。

v1 的本地求解走任务 2 的 :func:`src.services.challenge.pow.friendly.solve_friendly_v1`。
它内部的 ``run_pow`` 是同步阻塞调用（最坏约 3 秒），所以本模块用
``loop.run_in_executor`` 卸载，绝不在事件循环里直接跑。缺原生库时返回 ``None``，
此时直接 ``captcha-required``：本环境无法证明 v1 可解，交回人工。

**发现窗口**对源做了等价移植：``friendlyCaptcha.ts:62`` 在调 ``start()`` 之前最多等
``min(3000ms, 剩余预算)``，间隔 250ms（``:4``）。判据比源更实用：源把"挂载节点
或解字段存在"当作发现成功，本模块要求真的可驱动（``start()`` 就绪、legacy
``.frc-button`` 在，或已经拿到 token）——既没有入口又没有 token 的窗口只会空转到
``timeout``，不如把预算还回去。
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import functools
import math
import time
from collections.abc import Mapping
from typing import Any

from src.core.logging import get_logger
from src.services.challenge.budget import Budget
from src.services.challenge.pow.friendly import solve_friendly_v1
from src.services.challenge.types import Resolution
from src.services.challenge.waiters.base import WaitPage, elapsed_ms, main_world, quietly

logger = get_logger("challenge.solver.friendly")

# ``friendlyCaptcha.ts:4``：源实现的轮询间隔。
POLL_INTERVAL_MS = 250

# ``friendlyCaptcha.ts:62``：调 ``start()`` 之前最多等这么久让 widget 挂上
# （源写的是 ``min(3000, timeoutMs)``；预算更小时以预算为准）。
_DISCOVERY_MS = 3_000

# ``friendlyCaptcha.ts:5-6``：挂载节点与两个可能的解字段。
_WIDGET_SELECTOR = ".frc-captcha"
_SOLUTION_SELECTOR = 'input[name="frc-captcha-solution"], input[name="frc-captcha-response"]'

# ``friendlyCaptcha.ts:102``：v1 在嵌入文档里的触发控件。
_LEGACY_CONTROL_SELECTOR = ".frc-captcha .frc-button"

# ``friendlyCaptcha.ts:89``：源给 legacy 控件的点击预算上限（毫秒）。
_MAX_LEGACY_CLICK_MS = 750

# ``friendlyCaptchaPow.ts:86``：超过这个长度的 puzzle 直接视为无效。
_MAX_PUZZLE_CHARS = 2048

# ``pow/runtime.MAX_TIMEOUT_MS``：本地求解的硬上限（毫秒）。
_MAX_LOCAL_SOLVE_MS = 1_000

# ``friendlyCaptcha.ts:10-29``：一次 evaluate 同时读 input、挂载节点与 v1 puzzle。
_STATE_JS = """
() => {
  /* foxprofile:challenge:friendly-state */
  const usable = (value) => typeof value === "string" && value.length > 20 && !value.startsWith(".");
  const input = document.querySelector('input[name="frc-captcha-solution"], input[name="frc-captcha-response"]');
  const mount = document.querySelector(".frc-captcha");
  const widget = mount ? mount.frcWidget : null;
  let state = "";
  let response = "";
  try {
    state = widget && typeof widget.getState === "function" ? String(widget.getState()) : "";
  } catch (e) {
    state = "";
  }
  try {
    response = widget && typeof widget.getResponse === "function" ? String(widget.getResponse()) : "";
  } catch (e) {
    response = "";
  }
  const value = input instanceof HTMLInputElement && typeof input.value === "string" ? input.value : "";
  let puzzle = "";
  if (mount) {
    puzzle = mount.getAttribute("data-puzzle") || "";
    if (!puzzle) {
      const solver = mount.querySelector("frc-captcha-solver");
      if (solver) puzzle = solver.getAttribute("data-puzzle") || solver.getAttribute("puzzle") || "";
    }
  }
  return {
    present: Boolean(mount || input),
    verified: usable(value) || (state === "completed" && usable(response)),
    canStart: Boolean(widget && typeof widget.start === "function"),
    hasLegacyControl: Boolean(mount && mount.querySelector(".frc-button")),
    puzzle: puzzle,
  };
}
"""

# ``friendlyCaptcha.ts:76-84``：v2 只调一次 start()，异常不外抛。
_START_JS = """
() => {
  /* foxprofile:challenge:friendly-start */
  const mount = document.querySelector(".frc-captcha");
  const widget = mount ? mount.frcWidget : null;
  if (!widget || typeof widget.start !== "function") return false;
  try {
    widget.start();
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
    # frcWidget/getState/getResponse 都是 widget 写在页面世界里的对象，隔离世界读不到。
    payload = await _evaluate(page, main_world(_STATE_JS))
    return payload if isinstance(payload, Mapping) else None


async def _invoke_start(page: WaitPage) -> bool:
    """调用一次 ``frcWidget.start()``；入口缺失、抛错或整次 evaluate 失败都返回 False。"""
    # start() 挂在页面世界的 frcWidget 上，隔离世界拿到的是 undefined。
    return await _evaluate(page, main_world(_START_JS)) is True


def _is_verified(state: Mapping[str, Any]) -> bool:
    return bool(state.get("verified"))


def _is_drivable(state: Mapping[str, Any]) -> bool:
    """widget 已经能往下走：已验证、v2 的 ``start()`` 就绪，或 v1 的 legacy 控件在。

    只"存在 ``.frc-captcha``"不算：既没有 ``start()`` 也没有可点的 ``.frc-button``
    时本模块没有任何可执行的入口，继续等只会把预算空转成 ``timeout``。
    """
    return bool(state.get("verified") or state.get("canStart") or state.get("hasLegacyControl"))


async def _discover(page: WaitPage, budget: Budget, interval: int) -> Mapping[str, Any] | None:
    """有界等待 widget 挂载（源 ``friendlyCaptcha.ts:31-52,62``：最多 3s、250ms 一次）。

    上限取 ``min(_DISCOVERY_MS, budget.remaining())``，间隔沿用 ``poll_ms``；一旦
    发现可执行入口立即返回，不等满。窗口用 ``budget`` 自己的时钟计量（跟着 ``sleep``
    与探针的真实耗时走），预算耗尽也立即返回 ``None``，调用方据此区分"等满窗口仍
    不可驱动"与"没等到（预算先没了）"。
    """
    limit_ms = min(_DISCOVERY_MS, budget.remaining())
    started_ms = elapsed_ms(budget)
    while True:
        state = await _probe(page)
        if state is not None and _is_drivable(state):
            return state
        if budget.expired():
            return None
        spent_ms = elapsed_ms(budget) - started_ms
        if spent_ms >= limit_ms:
            return None
        await budget.sleep(min(interval, limit_ms - spent_ms))


def _decode_puzzle(puzzle: str) -> tuple[str, bytes] | None:
    """拆 ``signature.puzzleBase64``（``friendlyCaptchaPow.ts:86-92``）。

    畸形、超长或空 puzzle 一律返回 ``None``：调用方退回"只点 legacy 控件"，
    不把页面上的坏数据当成求解失败。
    """
    if len(puzzle) > _MAX_PUZZLE_CHARS:
        return None
    signature, separator, encoded = puzzle.partition(".")
    if not separator or not signature or not encoded:
        return None
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        return None
    return (signature, raw) if raw else None


def build_friendly_response(
    signature: str,
    puzzle: bytes,
    solutions: bytes,
    elapsed_ms: float,
) -> str:
    """按 ``friendlyCaptchaPow.ts:72-79`` 组装 v1 提交形态。

    ``signature.puzzleB64.solutionsB64.diagnosticsB64``，其中 diagnostics 是
    ``[0x01, elapsedSeconds 大端 u16]``，秒数向上取整并封顶 65535。
    """
    elapsed_seconds = math.ceil(max(0, int(round(elapsed_ms))) / 1000)
    elapsed_seconds = min(65535, elapsed_seconds)
    diagnostics = bytes((0x01, (elapsed_seconds >> 8) & 0xFF, elapsed_seconds & 0xFF))
    return ".".join(
        (
            signature,
            base64.b64encode(puzzle).decode("ascii"),
            base64.b64encode(solutions).decode("ascii"),
            base64.b64encode(diagnostics).decode("ascii"),
        )
    )


async def _solve_v1_locally(decoded: tuple[str, bytes], budget: Budget) -> str | None:
    """在 executor 里解一个已经拆好的 v1 puzzle，返回组装好的 response 或 ``None``。

    ``None`` 表示"没有本地解"：缺原生库、超时或解不出来，由调用方判
    ``captcha-required`` / ``timeout``。畸形 puzzle 在 :func:`_decode_puzzle`
    就被挡掉，不会走到这里。
    """
    signature, raw = decoded
    started = time.monotonic()
    loop = asyncio.get_running_loop()
    timeout_ms = min(_MAX_LOCAL_SOLVE_MS, max(1, budget.remaining()))
    # ``solve_friendly_v1`` 内部是同步阻塞的 ``run_pow``，必须卸载到线程池。
    solutions = await loop.run_in_executor(
        None,
        functools.partial(solve_friendly_v1, raw, timeout_ms=timeout_ms),
    )
    if solutions is None:
        return None
    return build_friendly_response(signature, raw, solutions, (time.monotonic() - started) * 1000.0)


async def _click_legacy_control(page: WaitPage, budget: Budget) -> bool:
    """点 v1 的 ``.frc-captcha .frc-button``（``friendlyCaptcha.ts:100-110``）。

    源在存在 provider frame 时优先点 frame 里的控件；本求解器的 page 协议只有
    ``locator``，不做 frame 分支（见任务报告）。点击失败只记 debug：widget 可能
    已经 auto start，继续轮询即可。
    """
    remaining = budget.remaining()
    if remaining <= 0:
        return False
    timeout = min(_MAX_LEGACY_CLICK_MS, remaining)
    try:
        await page.locator(_LEGACY_CONTROL_SELECTOR).first.click(timeout=timeout, force=True)
        return True
    except Exception as exc:  # 点击链路异常不能拖垮求解器
        logger.debug("Friendly v1 控件点击失败: %s", type(exc).__name__)
        return False


async def _drive_v1(page: WaitPage, budget: Budget, state: Mapping[str, Any]) -> Resolution | None:
    """驱动 v1 / legacy widget。

    有 ``data-puzzle``（或 ``frc-captcha-solver``）时先在 executor 里本地求解：
    这一步是能力门禁——缺原生库就说明本环境解不了 v1，直接 ``captcha-required``。
    解出来后按协议组装 response，但**不写回 DOM**（源在活页面里也不写），只用它
    确认协议完整并记 debug；真正的 token 仍由 widget 自己的 JS 生成。

    返回 ``None`` 表示"已尽力触发，继续轮询"。
    """
    puzzle = state.get("puzzle")
    decoded = _decode_puzzle(puzzle) if isinstance(puzzle, str) else None
    if decoded is not None:
        response = await _solve_v1_locally(decoded, budget)
        if response is None:
            if budget.expired():
                return "timeout"
            logger.debug("Friendly v1 本地求解不可用（缺原生库或不可行），交回人工")
            return "captcha-required"
        logger.debug(
            "Friendly v1 本地解已组装（%d 段、%d 字符）；源不写回 DOM，按源只触发 widget 控件",
            len(response.split(".")),
            len(response),
        )

    await _click_legacy_control(page, budget)
    return None


async def solve_friendly(page: WaitPage, budget: Budget, *, poll_ms: int = 250) -> Resolution:
    """驱动页面里的 Friendly Captcha widget，返回 ``ok`` / ``captcha-required`` / ``timeout``。

    - v2（有 ``frcWidget.start``）：调一次 ``start()`` 后轮询到 ``ok`` 或 ``timeout``；
    - v1（没有 ``start``）：有 puzzle 时先本地求解（缺库→``captcha-required``），
      然后点 legacy 控件并轮询；
    - 有界等待窗口（``min(3s, 预算)``）内一直既没有 ``start()`` 也没有 legacy 控件：
      立即 ``captcha-required``，不空转到 ``timeout``；
    - 预算在发现过程中先耗尽：``timeout``（"没等到"不等于"页面没有 widget"）；
    - 预算一开始就为空：``timeout``，且不碰页面。
    """
    if budget.expired():
        return "timeout"

    interval = max(1, int(poll_ms))
    state = await _discover(page, budget, interval)
    if state is None:
        if budget.expired():
            return "timeout"
        logger.debug("有界等待结束仍没有可驱动的 Friendly Captcha widget，交回人工")
        return "captcha-required"
    if _is_verified(state):
        return "ok"

    if state.get("canStart"):
        # 契约只要求一次；失败也不重试（widget 可能本来就是 auto start 模式）。
        await _invoke_start(page)
    else:
        degraded = await _drive_v1(page, budget, state)
        if degraded is not None:
            return degraded

    while not budget.expired():
        state = await _probe(page)
        if state is not None and _is_verified(state):
            return "ok"
        # ``Budget.sleep`` 自己按 deadline 截断，不会越过总预算。
        await budget.sleep(interval)
    return "timeout"


__all__ = ["POLL_INTERVAL_MS", "build_friendly_response", "solve_friendly"]
