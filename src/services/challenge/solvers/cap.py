"""CAP（``cap-widget`` Web Component）的触发式求解器（移植自
``trawl/packages/tiers/src/solvers/cap.ts``）。

**只触发，不写回。** 源的活页面路径从不设置隐藏 input：token 由 widget 自己的 JS
在 Web Worker 里算完 PoW 后填入。本模块照做——只调 ``solve()`` 或点 trigger，
然后轮询 token；业务表单也绝不提交。

与源的行号对照：

* ``cap.ts:4-22``（``hasCapWidget``）：3s 窗口内轮询 ``cap-widget``，满足其一即算
  可用——``typeof el.solve === "function"``，或 shadow root 里有
  ``.captcha-trigger, [part=trigger]``。
* ``cap.ts:36-39``：只考虑 ``getBoundingClientRect()`` 宽高 > 0 且
  ``visibility !== "hidden"`` 的 widget。
* ``cap.ts:41-48``：挑第一个**还没有 token** 的 widget；token 取
  ``el.tokenValue || hidden.value``，隐藏字段名由
  ``data-cap-hidden-field-name`` 决定，默认 ``cap-token``；全都有 token 即成功。
* ``cap.ts:51-53``：优先 ``void widget.solve().catch(() => {})``，不 await、不重试。
* ``cap.ts:55-67``：否则取 shadow 内 ``.captcha-trigger, [part=trigger]``，先
  ``scrollIntoView``，再按 box 中心调 ``page.mouse.click(x, y)``；trigger 不存在或
  带 ``disabled`` 属性即失败。
* ``cap.ts:69-84``：点完只轮询**这一个** widget 的 token；多个 widget 串行处理，
  避免并发跑多个 PoW worker。token 轮询按**裸 index** 取
  ``document.querySelectorAll("cap-widget")[index]``，**不查可见性**——PoW 期间
  widget 可能因重排/隐藏而短暂不可见，但 token 照样可能已经填入。
* ``cap.ts:86-88``：任何异常都只当作"没解"，整体失败且不重试。

与源相比的差异（见任务报告）：

- 源把 ``hasCapWidget`` 与 ``solveCap`` 分成两步；本模块只有一个入口，因此发现
  窗口要求"至少一个**可见**且可驱动的 widget"（有 token、有 ``solve()`` 或有
  trigger）。这样挂载后短暂隐藏、稍后才显示的 widget 仍有机会被驱动；窗口等满
  仍没有可驱动对象就立即 ``captcha-required``，不空转到 ``timeout``。可见性过滤
  只出现在发现/驱动阶段，token 轮询阶段不做过滤（与源 ``:70-80`` 一致）。

``solve()`` 在 Firefox 的隔离求值世界里可能不可见，所以点击路径是必需的；两条路径
都由 fake page 覆盖。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from src.core.logging import get_logger
from src.services.challenge.budget import Budget
from src.services.challenge.types import Resolution
from src.services.challenge.waiters.base import elapsed_ms, main_world, quietly

logger = get_logger("challenge.solver.cap")

# ``cap.ts:4``：源实现的轮询间隔（``sleep(Math.min(250, ...))``）。
POLL_INTERVAL_MS = 250

# ``cap.ts:4``：发现窗口（源 ``hasCapWidget`` 的默认 ``timeoutMs = 3000``）。
_DISCOVERY_MS = 3_000

# ``cap.ts:41-48``：一次读取所有可见 widget 的 token / 驱动入口。
_STATE_JS = """
() => {
  /* foxprofile:challenge:cap-state */
  const widgets = Array.from(document.querySelectorAll("cap-widget"));
  const visible = [];
  widgets.forEach((el, index) => {
    const box = el.getBoundingClientRect();
    if (!(box.width > 0 && box.height > 0 && getComputedStyle(el).visibility !== "hidden")) return;
    const name = el.getAttribute("data-cap-hidden-field-name") ?? "cap-token";
    const field = Array.from(el.querySelectorAll("input[type='hidden']")).find((input) => input.name === name);
    const token = el.tokenValue || (field ? field.value : undefined);
    const trigger = el.shadowRoot ? el.shadowRoot.querySelector(".captcha-trigger, [part=trigger]") : null;
    visible.push({
      index,
      hasToken: typeof token === "string" && token.length > 0,
      canSolve: typeof el.solve === "function",
      hasTrigger: Boolean(trigger),
      triggerDisabled: Boolean(trigger && trigger.hasAttribute("disabled")),
    });
  });
  return { widgets: visible };
}
"""

# ``cap.ts:51-53``：不 await 可能很长的 PoW promise，异步拒绝就地吞掉。
_SOLVE_JS = """
(index) => {
  /* foxprofile:challenge:cap-solve */
  const widget = document.querySelectorAll("cap-widget")[index];
  if (!widget || typeof widget.solve !== "function") return false;
  try {
    const result = widget.solve();
    if (result && typeof result.catch === "function") void result.catch(() => {});
    return true;
  } catch (e) {
    return false;
  }
}
"""

# ``cap.ts:56-62``：先滚到视野内，再把 trigger 的中心坐标交给 Python 点击。
_TRIGGER_JS = """
(index) => {
  /* foxprofile:challenge:cap-trigger */
  const widget = document.querySelectorAll("cap-widget")[index];
  if (!widget || !widget.shadowRoot) return null;
  const trigger = widget.shadowRoot.querySelector(".captcha-trigger, [part=trigger]");
  if (!trigger || trigger.hasAttribute("disabled")) return null;
  trigger.scrollIntoView({ block: "center", inline: "nearest", behavior: "instant" });
  const box = trigger.getBoundingClientRect();
  if (!(box.width > 0 && box.height > 0)) return null;
  return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
}
"""

# ``cap.ts:70-80``：token 轮询按裸 index 取 widget，**不查可见性**。PoW 期间
# widget 可能因重排/隐藏而从可见快照里消失，但 token 仍可能已经填入；这里只读
# 字段名与 token，非空即成功。
_TOKEN_JS = """
(index) => {
  /* foxprofile:challenge:cap-token */
  const widget = document.querySelectorAll("cap-widget")[index];
  if (!widget) return null;
  const name = widget.getAttribute("data-cap-hidden-field-name") ?? "cap-token";
  const field = Array.from(widget.querySelectorAll("input[type='hidden']")).find(
    (input) => input.name === name,
  );
  const token = widget.tokenValue || (field ? field.value : undefined);
  return typeof token === "string" && token.length > 0 ? token : null;
}
"""


class CapMouse(Protocol):
    """``page.mouse`` 上求解器用到的那一个方法（坐标点击，Playwright 语义）。"""

    async def click(self, x: float, y: float) -> None: ...


class CapPage(Protocol):
    """CAP 求解器需要的浏览器能力。

    比 ``waiters.base.WaitPage`` 多一个 ``mouse``：点击路径必须按坐标落到
    shadow DOM 里的 trigger 上。``waiters/base.py`` 不为本模块改动，避免影响其他
    等待器。
    """

    mouse: CapMouse

    async def evaluate(self, expression: str, arg: object = None) -> object: ...


async def _evaluate(page: CapPage, script: str, arg: object = None) -> object | None:
    """``page.evaluate`` 的安静版本：导航/脚本异常一律当作 ``None``。"""
    box: list[object] = []

    async def probe() -> None:
        box.append(await page.evaluate(script, arg))

    await quietly(probe())
    return box[0] if box else None


async def _probe(page: CapPage) -> Mapping[str, Any] | None:
    """读一次页面状态；读不到、返回畸形或结构不对时给 ``None``。"""
    # tokenValue 与 solve() 是 cap-widget 在页面世界上的属性/方法，隔离世界看不到。
    payload = await _evaluate(page, main_world(_STATE_JS))
    if not isinstance(payload, Mapping):
        return None
    if not isinstance(payload.get("widgets"), list):
        return None
    return payload


def _widgets(state: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """只保留快照里的合法 widget 项（防御伪页面返回的畸形数据）。"""
    raw = state.get("widgets")
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, Mapping)]


def _has_token(widget: Mapping[str, Any]) -> bool:
    return bool(widget.get("hasToken"))


def _is_usable(state: Mapping[str, Any]) -> bool:
    """发现窗口的判据：至少一个可见 widget 已经能往下走。

    "能往下走"包括三种情况：已有 token（直接成功）、``solve()`` 就绪、trigger
    存在（无论是否 disabled——与 ``cap.ts:14`` 一致；disabled 留给求解阶段立即
    失败，不在发现阶段空等）。只有可见元素、没有任何入口时继续等窗口，而不是把
    剩余预算空转到 ``timeout``。
    """
    return any(
        _has_token(widget) or bool(widget.get("canSolve")) or bool(widget.get("hasTrigger"))
        for widget in _widgets(state)
    )


def _pending(state: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """可见 widget 里第一个还没有 token 的（``cap.ts:41-48``）。"""
    for widget in _widgets(state):
        if not _has_token(widget):
            return widget
    return None


def _index_of(widget: Mapping[str, Any]) -> int | None:
    index = widget.get("index")
    if isinstance(index, bool) or not isinstance(index, int) or index < 0:
        return None
    return index


def _has_other_pending(state: Mapping[str, Any], index: int) -> bool:
    """除当前 widget 外是否还有未拿到 token 的可见 widget。"""
    return any(_index_of(widget) != index and not _has_token(widget) for widget in _widgets(state))


async def _discover(
    page: CapPage,
    budget: Budget,
    interval: int,
    discover_ms: int,
) -> Mapping[str, Any] | None:
    """有界等待 widget 挂载（源 ``cap.ts:4-22``：最多 3s、250ms 一次）。

    上限取 ``min(discover_ms, budget.remaining())``；窗口用 ``budget`` 自己的时钟
    计量（跟着 ``sleep`` 与探针的真实耗时走），预算耗尽也立即返回 ``None``，调用方
    据此区分"等满窗口仍没有可驱动 widget"与"没等到（预算先没了）"。
    """
    limit_ms = min(max(0, int(discover_ms)), budget.remaining())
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


async def _drive(page: CapPage, widget: Mapping[str, Any], index: int) -> bool:
    """驱动一个 widget：优先 ``solve()``，否则点 trigger（``cap.ts:51-67``）。"""
    if widget.get("canSolve"):
        # solve() 是页面世界的自定义元素方法，隔离世界取不到，必须走主世界。
        return await _evaluate(page, main_world(_SOLVE_JS), index) is True
    if not widget.get("hasTrigger") or widget.get("triggerDisabled"):
        return False
    # trigger 只是 open shadow root 里的普通 DOM，隔离世界就能读，不需要主世界前缀。
    point = await _evaluate(page, _TRIGGER_JS, index)
    if not isinstance(point, Mapping):
        return False
    x = point.get("x")
    y = point.get("y")
    if (
        isinstance(x, bool)
        or isinstance(y, bool)
        or not isinstance(x, (int, float))
        or not isinstance(y, (int, float))
    ):
        return False
    try:
        await page.mouse.click(float(x), float(y))
    except Exception as exc:  # 点击链路异常不能拖垮求解器
        logger.debug("CAP trigger 点击失败: %s", type(exc).__name__)
        return False
    return True


async def _await_token(
    page: CapPage,
    budget: Budget,
    interval: int,
    index: int,
) -> bool:
    """只轮询当前 widget 的 token（``cap.ts:69-84``）；预算耗尽给 ``False``。

    用 :data:`_TOKEN_JS` 按裸 index 读取，**不做可见性过滤**：widget 在 PoW 期间
    短暂不可见时，token 仍可能已经填入，源在这种情况下会照常读到。
    """
    while not budget.expired():
        # tokenValue 是页面世界的属性（hidden input 只是兜底），必须走主世界才能读到。
        token = await _evaluate(page, main_world(_TOKEN_JS), index)
        if isinstance(token, str) and token:
            return True
        # ``Budget.sleep`` 自己按 deadline 截断，不会越过总预算。
        await budget.sleep(interval)
    return False


async def solve_cap(
    page: CapPage,
    budget: Budget,
    *,
    poll_ms: int = POLL_INTERVAL_MS,
    discover_ms: int = _DISCOVERY_MS,
) -> Resolution:
    """驱动页面里的 ``cap-widget``，返回 ``ok`` / ``captcha-required`` / ``timeout``。

    需要 ``page.mouse.click(x, y)``（坐标点击 shadow DOM 内的 trigger）；其余只用到
    ``page.evaluate``。token 轮询按裸 index 读取，不受可见性过滤影响
    （``cap.ts:70-80``）。

    - ``ok``：所有可见 widget 的 token 都非空（``cap.ts:41-49``）；
    - ``captcha-required``：有界窗口（``min(discover_ms, 预算)``）内没有可驱动的
      可见 widget；页面没有可见 widget；trigger 缺失/``disabled``/没有 box；单次
      ``solve()`` 或点击失败。源不重试，这些情况交回人工，不把剩余预算空转到
      ``timeout``；
    - ``timeout``：发现或等待 token 途中预算耗尽（"没等到"不等于"页面没有"）。
      预算一开始就为空时直接返回它，不碰页面。
    """
    if budget.expired():
        return "timeout"

    interval = max(1, int(poll_ms))
    state = await _discover(page, budget, interval, discover_ms)
    if state is None:
        if budget.expired():
            return "timeout"
        logger.debug("有界等待结束仍没有可驱动的 CAP widget，交回人工")
        return "captcha-required"

    while True:
        widget = _pending(state)
        if widget is None:
            return "ok"
        if budget.expired():
            return "timeout"
        index = _index_of(widget)
        if index is None:
            return "captcha-required"
        if not await _drive(page, widget, index):
            logger.debug("CAP widget 驱动失败（无 solve()、trigger 不可用或点击失败），交回人工")
            return "captcha-required"
        if not await _await_token(page, budget, interval, index):
            return "timeout"
        # 当前 widget 还没有同胞待处理时，它的 token 已经足以判定成功；不必再探
        # 一次可见快照（源的成功判据同样是 token 非空）。
        if not _has_other_pending(state, index):
            return "ok"
        # 串行推进：拿回最新可见快照，下一轮再挑下一个还没有 token 的 widget。
        next_state = await _probe(page)
        if next_state is None:
            return "timeout"
        state = next_state


__all__ = ["POLL_INTERVAL_MS", "solve_cap"]
