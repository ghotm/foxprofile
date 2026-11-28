"""Turnstile 独立 widget 的等待器。

与 ``wait_cloudflare`` 的分工：那是 Cloudflare **间歇页**（整页 challenge platform），
终态证据是 ``cf_clearance``；这里等的是页面自己嵌入的 Turnstile widget（检测层的
``cloudflare-turnstile`` / embedded 模式）。独立 widget 只产出一枚一次性 token，
不会下发 ``cf_clearance``，所以**不能**用 ``wait_cloudflare`` 等它。

对应源实现 ``solvers/turnstile.ts:47-79``（``observeTurnstile``），成功判据只有三条：

1. ``input[name="cf-turnstile-response"]`` 的 ``value`` 长度 > 10；
2. ``turnstile.getResponse()`` 返回长度 > 10（页面没有 ``turnstile`` 或它抛错都算
   "没有 token"，绝不能让异常冒出来）；
3. 曾经存在的 token 节点被移除 —— token 一生成就被页面的回调消费掉时，轮询看不到
   值，只能靠"节点消失"这个宽容证据（源实现已知的假阳性来源，``consumedToken``）。

本模块另补一条**离线判据**：

4. widget 曾经存在、随后整个消失，且 ``detect_challenge_type(html)`` 不再命中
   ``cloudflare-turnstile`` / ``cloudflare-interstitial`` —— Cloudflare 间歇页
   自行放行时是整页替换，widget 从不产生 token，只靠前三条会误判成
   ``captcha-required``。首次观测就没有 widget 时**不**适用（保持原语义）。

**勾选态不算成功**：``aria-checked=true`` 只说明点上了，token 还没出，必须继续轮询。

点击不做在这里：调用方注入 ``click``（任务 6 传 ``click_cloudflare(page, budget,
allow_keyboard=False)``），本模块不碰 frame / shadow DOM。回调返回什么、抛不抛异常
都不影响 ``Resolution`` —— 源实现同样只把点击当作"推一把"。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping

from src.core.logging import get_logger

from ..budget import Budget
from ..detect import detect_challenge_type
from ..types import Resolution
from .base import WaitPage, content_of, elapsed_ms, main_world, quietly

logger = get_logger("challenge.turnstile")

# ``turnstile.ts:50``：字符串长度严格大于 10 才算 token（10 个字符仍不算）。
_TOKEN_MIN_LENGTH = 10

# 判据 ④：HTML 仍命中这两类就说明 widget / 间歇页还在，不能算放行。
_WIDGET_CHALLENGE_TYPES = frozenset({"cloudflare-turnstile", "cloudflare-interstitial"})

# 判据 ①：一次 evaluate 同时带回"节点是否存在"与"最长的一个 value"。
# 用 querySelectorAll 而不是 querySelector，和源实现的 ``.some(valid)`` 一致：
# 多个同名输入里任意一个有合格 token 就算通过。
_TOKEN_INPUT_JS = """
() => {
  const fields = document.querySelectorAll('input[name="cf-turnstile-response"]');
  let value = "";
  for (const field of fields) {
    const current = typeof field.value === "string" ? field.value : "";
    if (current.length > value.length) value = current;
  }
  return { present: fields.length > 0, value };
}
"""

# 判据 ②：``turnstile.ts:67-72``。未定义 / 没有 getResponse 一律返回空串；
# getResponse 自己抛错时让 evaluate 抛，外层 quiet 掉（等价于源实现的 catch false）。
_TURNSTILE_API_JS = """
() => {
  if (typeof turnstile === "undefined" || !turnstile) return "";
  if (typeof turnstile.getResponse !== "function") return "";
  const value = turnstile.getResponse();
  return typeof value === "string" ? value : "";
}
"""


class _NodeWatch:
    """跨轮次记住"token 节点曾经出现过"，即判据 ③ 的基线。

    页面从一开始就没有这个节点（widget 还没渲染，或根本不是独立 widget）时不能
    算成功；只有"观察到过、后来消失"才成立，否则任何没有节点的页面都会秒判 ok。
    """

    __slots__ = ("seen",)

    def __init__(self) -> None:
        self.seen = False


def _has_token(value: object) -> bool:
    """源实现的 ``valid()``：字符串且长度严格大于 10。"""
    return isinstance(value, str) and len(value) > _TOKEN_MIN_LENGTH


async def _evaluate(page: WaitPage, script: str) -> object | None:
    """``page.evaluate`` 的安静版本：返回结果，导航/脚本异常一律当作 ``None``。

    复用 ``base.quietly`` 吞异常，返回值通过闭包带出来（``quietly`` 只返回 None）。
    """
    box: list[object] = []

    async def probe() -> None:
        box.append(await page.evaluate(script))

    await quietly(probe())
    return box[0] if box else None


async def _dom_state(page: WaitPage) -> tuple[bool, str] | None:
    """读主文档里的 token 节点；读不到（导航中）返回 ``None``。

    返回 ``(节点是否存在, 最长的 value)``。节点在读的瞬间是否存在，是判据 ③
    唯一能依赖的观测量。
    """
    payload = await _evaluate(page, _TOKEN_INPUT_JS)
    if not isinstance(payload, Mapping):
        return None
    value = payload.get("value")
    return bool(payload.get("present")), value if isinstance(value, str) else ""


async def _token_ready(
    page: WaitPage, watch: _NodeWatch, state: tuple[bool, str] | None = None
) -> bool:
    """按源实现的三条判据判断这一轮是否已经拿到 token。

    顺序照搬 ``turnstile.ts:65-73``：先看节点里的值，再看节点是否被消费，最后问
    ``turnstile.getResponse()``。``aria-checked`` 之类的勾选态完全不参与判定。
    ``state`` 允许调用方复用本轮已经读到的 DOM 观测，避免重复 ``evaluate``。
    """
    if state is None:
        state = await _dom_state(page)
    if state is not None:
        present, value = state
        if _has_token(value):
            return True
        if present:
            watch.seen = True
        elif watch.seen:
            # 节点曾经在、现在没了：token 很可能已经生成并被页面回调消费。
            return True
    # turnstile 全局与 getResponse() 都在页面世界，隔离世界读到的是 undefined。
    return _has_token(await _evaluate(page, main_world(_TURNSTILE_API_JS)))


async def _widget_released(page: WaitPage) -> bool:
    """判据 ④：读 HTML 判断 widget 是否已随挑战页一起消失。

    调用方只在"此前见过 widget、这一轮 DOM 里已没有 token 节点"时调用，因此
    "一开始就没有 widget"不会走到这里。HTML 读不到（导航中）时返回 ``False``，
    不能把空文档当成干净页面。
    """
    html = await content_of(page)
    if not html.strip():
        return False
    return detect_challenge_type(html) not in _WIDGET_CHALLENGE_TYPES


async def wait_turnstile_widget(
    page: WaitPage,
    budget: Budget,
    *,
    click: Callable[[], Awaitable[object]] | None = None,
    click_interval_ms: int = 2000,
    max_clicks: int = 3,
    poll_ms: int = 300,
) -> Resolution:
    """等页面内嵌的 Turnstile widget 出 token。

    返回：

    - ``ok``：四条判据任一成立（token 值、``turnstile.getResponse()``、token 节点
      曾经存在后消失、widget 曾经存在后整页被换成非挑战内容）；
    - ``captcha-required``：``click`` 给了，并且 ``max_clicks`` 次点击都做完、之后
      又观察过一轮仍无 token。点击用尽**先于**超时判定：即使此时预算也已耗尽，
      仍然报这个（"已经尽力点过了"比"再等也没用"更准确）；
    - ``timeout``：预算耗尽仍没有 token。``click=None`` 时只会得到这个结果。

    点击节奏与源实现一致：首轮立即点一次，之后每 ``click_interval_ms`` 一次，最多
    ``max_clicks`` 次（源实现无次数上限，这里加上限以免烧光整站预算）。剩余预算
    不足一个 ``click_interval_ms`` 时不再点击、只观察（``turnstile.ts:33`` 的
    ``deadline - now > 2000``）。``click`` 的返回值与异常都不参与判定，异常只进
    debug 日志；``click_interval_ms <= 0`` 等于取消节流（每个轮次都点一次，仍受
    ``max_clicks`` 约束）。
    """
    clicks_left = max(0, max_clicks) if click is not None else 0
    # 源实现 ``lastClick`` 初值为 0、时钟是 epoch 毫秒，所以首次观测就点；这里用
    # 负间隔复刻"首轮立即点一次"（与 ``wait_cloudflare`` 的写法一致）。
    last_click = -click_interval_ms
    watch = _NodeWatch()
    # 判据 ④ 的基线：widget 是否真的出现过。首次观测就读 HTML，若一开始就没有
    # widget（``initial_checked`` 为真、``widget_seen`` 为假）则不再重复读页面。
    widget_seen = False
    initial_checked = False

    while True:
        if budget.expired():
            # 点击用尽先于超时判定：预算和点击同时耗尽时报 captcha-required。
            return "captcha-required" if click is not None and clicks_left == 0 else "timeout"

        state = await _dom_state(page)
        if await _token_ready(page, watch, state=state):
            return "ok"

        # 判据 ④ 只在 DOM 里没有 token 节点时成立；首次观测必须先确认 widget
        # 确实存在过，否则任何没有 widget 的页面都会秒判 ok。
        if state is not None and not state[0]:
            if not initial_checked:
                html = await content_of(page)
                if html.strip():
                    initial_checked = True
                    widget_seen = detect_challenge_type(html) in _WIDGET_CHALLENGE_TYPES
            elif widget_seen and await _widget_released(page):
                return "ok"

        if click is None:
            await budget.sleep(poll_ms)
            continue

        if clicks_left == 0:
            # 最后一轮点击之后又观察了一轮仍无 token：交给人工。
            return "captcha-required"

        now = elapsed_ms(budget)
        # ``turnstile.ts:33``：``deadline - now > 2000``。剩余预算不足一个点击
        # 间隔时不再点，只观察——否则点击后没有留给 token 出现的窗口。
        if budget.remaining() > click_interval_ms and now - last_click >= click_interval_ms:
            last_click = now
            clicks_left -= 1  # 计的是尝试次数：点击抛异常也算用掉一次，避免空转
            try:
                segment = await click()
            except Exception as exc:  # 点击链路异常不能拖垮等待器
                logger.debug("turnstile widget click failed: %s", type(exc).__name__)
            else:
                logger.debug("turnstile widget click attempt: %r", segment)

        await budget.sleep(poll_ms)
