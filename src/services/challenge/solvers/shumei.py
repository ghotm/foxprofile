"""数美 ``spatial_select`` 点选求解器（驱动层）。

识别算法在 :mod:`shumei_image`（纯 Pillow、可离线单测）；这一层只负责"看 widget、
截题图、点一下、等结果"，对应 ``trawl/packages/tiers/src/solvers/shumei.ts`` 的
``solveShumei``（``:65-135``）。**不写回 rid、不读回调**——源实现同样只把 widget
驱动到"它自己认为完成了"，外层复核是另一回事。

流程（括号里是源实现的语义）：

1. 发现（``:39-63``）：状态探针要求恰好 1 个 ``.shumei_captcha_wrapper``（排除
   ``template/noscript``）且 ``class`` 含 ``mode-spatial_select``；多 root 或其它题型
   （``slide/select/icon_select/seq_select``）立刻放弃。只有页面里有 ``smcp*.js`` /
   ``initSMCaptcha(`` 时才在 ``min(discover_ms, 剩余预算)`` 内等 SDK 挂载。
2. 等题图（``:79-84``）：轮询到 ``img.complete && naturalWidth > 0``；``id`` 必须与
   首次发现时一致（防止 SDK 换了整个 widget）。
3. 取图（``:85-107``）：``scroll_into_view_if_needed()`` → **重读状态**（滚动后坐标
   才算数）→ 尺寸守卫 → ``locator.screenshot(scale="css")``。元素截图和
   ``locator.click(position=)`` 的原点都是元素 padding box，天然同源。
4. 分析（``:108-111``）：:func:`analyze_click_captcha` 只认"最小 + 单一颜色"，取
   最小连通块的 **bbox 中心**。
5. 点击（``:112-118``）：点前再读一次状态，``id/src/prompt`` 任一变化就 ``continue``
   重新取图——SDK 换图后旧坐标已经毫无意义。
6. 结果（``:120-129``）：窗口 ``min(4s, 剩余预算)``、每 ``poll_ms``：``verified`` 且
   可见 → ``ok``；弹窗不可见 → 失败；``loaded`` 但 ``src`` 变了 → 下一轮重取图。
7. 最多 ``max_attempts`` 轮（源固定 3）；异常只记 ``debug``。

与源的**有意偏差**（详见 task-3 报告）：

* 用 ``locator.screenshot(scale="css")`` 代替 ``page.screenshot(clip=...)``（测绘报告
  §2.3 的建议）：元素截图与 ``click(position=)`` 共用 padding box 原点，绕开 clip 的
  视口/文档坐标歧义；DPR≠1 时按 CSS 盒子 resize 后再分析。
* PNG 先读 IHDR 宽高做像素上限校验，再交给 Pillow 解码（源 ``:105-107`` 同思路），
  不让超大截图进解码器。
* 成功判据按任务契约收成 ``verified`` **且可见**；预算耗尽单独报 ``timeout``，
  源只返回一个 ``boolean``。
"""

from __future__ import annotations

import io
import math
import struct
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from PIL import Image

from src.core.logging import get_logger
from src.services.challenge.budget import Budget
from src.services.challenge.solvers.shumei_image import MAX_SHUMEI_PIXELS, analyze_click_captcha
from src.services.challenge.types import Resolution
from src.services.challenge.waiters.base import elapsed_ms

logger = get_logger("challenge.solver.shumei")

# ------------------------------------------------------------------ 选择器 / 类名
#
# 与 ``shumei.ts:5-6,15,24,31`` 逐字一致。

WIDGET = ".shumei_captcha_wrapper"
IMAGE = ".shumei_captcha_loaded_img_bg"
IMAGE_LOCATOR = f"{WIDGET} {IMAGE}"
SUCCESS = ".shumei_captcha_slide_wrapper.select_success"
PROMPT = ".shumei_captcha_slide_tips"
SPATIAL_MODE = "mode-spatial_select"

# ------------------------------------------------------------------ 时间与尺寸常量

_DISCOVERY_MS = 3_000  # ``shumei.ts:73``：等 widget 挂上（源 ``min(3s, remaining)``）
_WIDGET_POLL_MS = 150  # ``shumei.ts:60``：发现窗口轮询
_RESULT_WINDOW_MS = 4_000  # ``shumei.ts:120``
_SCROLL_TIMEOUT_MS = 1_000  # ``shumei.ts:86``
_CLICK_TIMEOUT_MS = 1_000  # ``shumei.ts:116``
_SCREENSHOT_TIMEOUT_MS = 1_500  # ``shumei.ts:101``
_MAX_WIDTH = 1_024  # ``shumei.ts:92``
_MAX_HEIGHT = 512  # ``shumei.ts:93``
_MIN_PNG_BYTES = 24  # ``shumei.ts:104``：比最小合法 PNG 还短
_MAX_PNG_BYTES = 2_000_000  # ``shumei.ts:104``
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


# ------------------------------------------------------------------ 页面契约


class ShumeiPage(Protocol):
    """只声明求解器真正用到的能力；测试用 fake page，不 import playwright。"""

    async def evaluate(self, expression: str, arg: object = None) -> object: ...

    def locator(self, selector: str) -> Any: ...


# ------------------------------------------------------------------ JS 探针
#
# 每个脚本都带 ``/* foxprofile:challenge:shumei-* */`` 标记：既方便线上调试时在
# devtools 里搜到，也让 fake page 能稳定分派。

# ``shumei.ts:8-37``：widget 状态。非"恰好 1 个且 spatial_select"时返回 ``undefined``，
# 这样 Python 侧一个 ``None`` 就能同时表达"没有 widget"和"题型不支持"。
_STATE_JS = r"""
({ widget, image }) => {
  /* foxprofile:challenge:shumei-state */
  const roots = [...document.querySelectorAll(widget)].filter(
    (el) => !el.closest("template,noscript"),
  );
  if (roots.length !== 1) return;
  const root = roots[0];
  if (!root.classList.contains("mode-spatial_select")) return;
  const visible =
    root.getBoundingClientRect().width > 0 &&
    getComputedStyle(root).visibility !== "hidden";
  const img = root.querySelector(image);
  const box = img?.getBoundingClientRect();
  return {
    id: root.id,
    visible,
    verified: Boolean(root.querySelector(".shumei_captcha_slide_wrapper.select_success")),
    src: img?.currentSrc || img?.src,
    width: box?.width ?? 0,
    height: box?.height ?? 0,
    x: box?.x ?? 0,
    y: box?.y ?? 0,
    loaded: Boolean(img?.complete && img.naturalWidth > 0),
    prompt: root.querySelector(".shumei_captcha_slide_tips")?.textContent?.trim() ?? "",
  };
}
"""

# ``shumei.ts:46-57``：是否值得继续等。多 root / 其它题型直接 ``false``（源注释
# ``:50``：只支持 spatial_select）；否则只有 SDK 初始化迹象才等。
_INITIALIZING_JS = r"""
(widget) => {
  /* foxprofile:challenge:shumei-initializing */
  const roots = [...document.querySelectorAll(widget)];
  if (
    roots.length > 1 ||
    roots.some((root) =>
      /\bmode-(?:slide|auto_slide|select|icon_select|seq_select)\b/.test(root.className),
    )
  ) {
    return false;
  }
  return [...document.scripts].some(
    (script) =>
      /\/smcp(?:\.min)?\.js(?:[?#]|$)/i.test(script.src) ||
      /\binitSMCaptcha\s*\(/.test(script.textContent ?? ""),
  );
}
"""


# ------------------------------------------------------------------ 小工具


@dataclass(frozen=True, slots=True)
class _WidgetState:
    """``widgetState()`` 的快照（``shumei.ts:21-32``），字段一一对应。"""

    id: str
    visible: bool
    verified: bool
    loaded: bool
    src: str | None
    prompt: str
    width: float
    height: float
    x: float
    y: float


async def _evaluate(page: ShumeiPage, expression: str, arg: object = None) -> object | None:
    """``page.evaluate`` 的安静版本：导航/脚本异常一律当作 ``None``。

    这里所有脚本都只读 DOM，不碰页面 JS 对象，所以不加 ``mw:`` 前缀；隔离世界
    读 DOM 与主世界没有区别。
    """
    try:
        return await page.evaluate(expression, arg)
    except Exception as error:  # noqa: BLE001 - 源 ``:36,57`` 处处 .catch()
        logger.debug("evaluate 失败，按『页面里没有』处理：%s", error)
        return None


def _number(payload: Mapping[str, Any], key: str) -> float:
    """取一个有限数值；缺失/畸形给 ``0.0``（与 JS 的 ``?? 0`` 同义）。"""
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    if not math.isfinite(value):
        return 0.0
    return float(value)


def _text(payload: Mapping[str, Any], key: str) -> str:
    value = payload.get(key)
    return value if isinstance(value, str) else ""


def _as_state(payload: object) -> _WidgetState | None:
    """把 JS 返回的对象收成 :class:`_WidgetState`；``undefined``/畸形给 ``None``。"""
    if not isinstance(payload, Mapping):
        return None
    return _WidgetState(
        id=_text(payload, "id"),
        visible=bool(payload.get("visible")),
        verified=bool(payload.get("verified")),
        loaded=bool(payload.get("loaded")),
        src=_text(payload, "src") or None,
        prompt=_text(payload, "prompt"),
        width=_number(payload, "width"),
        height=_number(payload, "height"),
        x=_number(payload, "x"),
        y=_number(payload, "y"),
    )


async def _widget_state(page: ShumeiPage) -> _WidgetState | None:
    """``shumei.ts:8-37``：当前 widget 快照；不存在/题型不支持给 ``None``。"""
    return _as_state(await _evaluate(page, _STATE_JS, {"widget": WIDGET, "image": IMAGE}))


def _decode_png(raw: object, *, max_pixels: int) -> Image.Image | None:
    """截图字节 → RGBA 图像；先校验 PNG/尺寸，再解码（防解压炸弹）。

    源 ``:104-107`` 用 ``Buffer.readUInt32BE(16/20)`` 读 IHDR 宽高；这里同样在
    ``Image.open`` **之前**就按字节拒绝超大图，别把 8K 截图的解码压力全交给 Pillow。
    """
    if not isinstance(raw, (bytes, bytearray)):
        return None
    png = bytes(raw)
    if len(png) < _MIN_PNG_BYTES or len(png) > _MAX_PNG_BYTES:
        logger.debug("截图字节数非法：%d", len(png))
        return None
    if png[:8] != _PNG_SIGNATURE:
        logger.debug("截图不是 PNG")
        return None
    width, height = struct.unpack(">II", png[16:24])
    if width < 1 or height < 1 or width * height > max_pixels:
        logger.debug("截图尺寸超上限：%dx%d（上限 %d px）", width, height, max_pixels)
        return None
    try:
        image = Image.open(io.BytesIO(png))
        image.load()
    except Exception as error:  # noqa: BLE001 - 解码失败就是"这张图不能用"
        logger.debug("截图解码失败：%s", error)
        return None
    if image.width * image.height > max_pixels:
        return None
    return image.convert("RGBA")


def _fit_to_box(image: Image.Image, width: float, height: float) -> Image.Image:
    """把截图归一到元素 CSS 尺寸（已经是目标尺寸就原样返回）。

    ``screenshot(scale="css")`` 正常情况下已经相等；DPR≠1 或实现忽略 ``scale`` 时，
    用这一步兜底。坐标换算的分母必须是**实际分析的那张图**的尺寸，所以先归一。
    """
    target = (max(1, round(width)), max(1, round(height)))
    if image.size == target:
        return image
    logger.debug("截图 %dx%d 与 CSS 盒子 %dx%d 不一致，先归一", *image.size, *target)
    return image.resize(target, Image.Resampling.LANCZOS)


def _expired_resolution(budget: Budget) -> Resolution:
    """预算先没了就报 ``timeout``，页面确实不支持才是 ``captcha-required``。"""
    return "timeout" if budget.expired() else "captcha-required"


# ------------------------------------------------------------------ 发现


async def has_shumei_widget(page: ShumeiPage, budget: Budget, *, discover_ms: int = 3_000) -> bool:
    """``shumei.ts:39-63``：页面上是否有**可解**的数美 spatial_select widget。

    看到可见状态就为真；多 root / 其它题型直接为假（源 ``:45-51``）；只有
    ``smcp*.js`` / ``initSMCaptcha(`` 才在 ``min(discover_ms, 剩余预算)`` 内轮询等
    SDK 挂载。文档里提到数美不算——那样会把普通页面拖进 solver。
    """
    if budget.expired():
        return False
    state = await _widget_state(page)
    if state is not None and state.visible:
        return True

    payload = await _evaluate(page, _INITIALIZING_JS, WIDGET)
    if payload is not True:
        return False

    limit_ms = min(max(0, int(discover_ms)), budget.remaining())
    started_ms = elapsed_ms(budget)
    while not budget.expired():
        spent_ms = elapsed_ms(budget) - started_ms
        if spent_ms >= limit_ms:
            return False
        await budget.sleep(min(_WIDGET_POLL_MS, limit_ms - spent_ms))
        state = await _widget_state(page)
        if state is not None and state.visible:
            return True
    return False


# ------------------------------------------------------------------ 点击与结果


async def _await_result(
    page: ShumeiPage,
    budget: Budget,
    *,
    initial_id: str,
    clicked_src: str | None,
    interval: int,
) -> Resolution | None:
    """结果窗口（``shumei.ts:120-129``）。

    返回 ``"ok"`` / ``"captcha-required"`` / ``"timeout"`` 表示这一轮已有结论；
    ``None`` 表示"被拒且换了新题图"，调用方应该重新取图再来一轮。窗口自然走完也
    返回 ``None``（源 for 循环会继续下一轮，不会立刻判失败）。
    """
    limit_ms = min(_RESULT_WINDOW_MS, budget.remaining())
    started_ms = elapsed_ms(budget)
    while not budget.expired():
        result = await _widget_state(page)
        if result is None or result.id != initial_id:
            logger.debug("结果窗口里 widget 消失了或被重建，交回人工")
            return "captcha-required"
        # ``:125``：只有原 SDK 的显式成功态算通过；关掉弹窗不算。
        if result.verified and result.visible:
            return "ok"
        if not result.visible:
            logger.debug("弹窗已关闭但没有成功态，判失败")
            return "captcha-required"
        if result.loaded and result.src != clicked_src:
            logger.debug("题图已换（被拒），重新取图")
            return None
        spent_ms = elapsed_ms(budget) - started_ms
        if spent_ms >= limit_ms:
            return None
        await budget.sleep(min(interval, limit_ms - spent_ms))
    return "timeout" if budget.expired() else None


# ------------------------------------------------------------------ 公共 API


async def solve_shumei(
    page: ShumeiPage,
    budget: Budget,
    *,
    max_attempts: int = 3,
    poll_ms: int = 100,
    max_pixels: int = MAX_SHUMEI_PIXELS,
) -> Resolution:
    """驱动数美 ``spatial_select``，返回 ``ok`` / ``captcha-required`` / ``timeout``。

    * ``ok``：观察到可见的 ``.select_success``（``shumei.ts:24,125``）；
    * ``captcha-required``：题型不支持（非 spatial_select、多 root）、提示语不是
      "最小 + 单一颜色"、没有可点色块、尺寸超限、3 轮都被拒——这些交回人工；
    * ``timeout``：预算在推进途中耗尽（含结果窗口被预算截断）。
    """
    if budget.expired():
        return "timeout"
    try:
        return await _solve(
            page,
            budget,
            interval=max(1, int(poll_ms)),
            attempts=max(1, int(max_attempts)),
            max_pixels=max(1, int(max_pixels)),
        )
    except Exception as error:  # noqa: BLE001 - 源 ``:131-134`` 的 catch-all
        logger.debug("数美求解异常，交回外层：%s", error)
        return _expired_resolution(budget)


async def _solve(
    page: ShumeiPage,
    budget: Budget,
    *,
    interval: int,
    attempts: int,
    max_pixels: int,
) -> Resolution:
    if not await has_shumei_widget(page, budget, discover_ms=_DISCOVERY_MS):
        return _expired_resolution(budget)

    initial = await _widget_state(page)
    if initial is None or not initial.visible:
        return _expired_resolution(budget)
    if initial.verified:
        return "ok"

    attempt = 0
    while attempt < attempts and not budget.expired():
        state = await _widget_state(page)
        # ``:80-83``：等 img.complete && naturalWidth > 0，每 100ms。
        while state is not None and state.visible and not state.loaded and not budget.expired():
            await budget.sleep(interval)
            state = await _widget_state(page)
        if state is None or not state.visible or not state.loaded or state.id != initial.id:
            return _expired_resolution(budget)

        # ``:85-88``：滚动后再读一次——坐标/尺寸以滚动后的视口为准。
        image = page.locator(IMAGE_LOCATOR)
        await image.scroll_into_view_if_needed(
            timeout=max(1, min(_SCROLL_TIMEOUT_MS, budget.remaining()))
        )
        state = await _widget_state(page)
        if state is None or not state.visible or state.id != initial.id:
            return _expired_resolution(budget)
        if budget.expired():
            return "timeout"

        # ``:89-96``：固定上限 + 调用方的像素配额。
        if (
            state.width < 1
            or state.height < 1
            or state.width > _MAX_WIDTH
            or state.height > _MAX_HEIGHT
            or state.width * state.height > max_pixels
        ):
            logger.debug(
                "题图尺寸不接受：%.1fx%.1f（上限 %dx%d / %d px）",
                state.width,
                state.height,
                _MAX_WIDTH,
                _MAX_HEIGHT,
                max_pixels,
            )
            return "captcha-required"

        png = await image.screenshot(
            scale="css",
            timeout=max(1, min(_SCREENSHOT_TIMEOUT_MS, budget.remaining())),
        )
        if budget.expired():
            return "timeout"
        decoded = _decode_png(png, max_pixels=max_pixels)
        if decoded is None:
            return "captcha-required"
        fitted = _fit_to_box(decoded, state.width, state.height)
        target = analyze_click_captcha(fitted, state.prompt)
        if target is None:
            logger.debug("没有可点的目标（提示语 %r）", state.prompt)
            return "captcha-required"

        # ``:112-114``：SDK 换图很快，点之前必须确认还是同一张题、同一句提示。
        current = await _widget_state(page)
        if current is None or not current.visible or current.id != initial.id:
            return _expired_resolution(budget)
        if budget.expired():
            return "timeout"
        if current.src != state.src or current.prompt != state.prompt:
            logger.debug("分析期间题图/提示语已变，重新取图（不点旧坐标）")
            attempt += 1
            continue

        # ``:115-118``：bbox 中心是**解码图像素**，除以实际分析的图宽高、乘当前
        # CSS 盒子，才是 ``locator.click(position=)`` 要的相对坐标。
        position = {
            "x": target.bx * current.width / fitted.width,
            "y": target.by * current.height / fitted.height,
        }
        logger.debug(
            "点击 (%.1f, %.1f)：颜色 %s，面积 %d，来源 %dx%d",
            position["x"],
            position["y"],
            target.color,
            target.area,
            *fitted.size,
        )
        await image.click(
            timeout=max(1, min(_CLICK_TIMEOUT_MS, budget.remaining())),
            position=position,
        )
        if budget.expired():
            return "timeout"

        outcome = await _await_result(
            page,
            budget,
            initial_id=initial.id,
            clicked_src=state.src,
            interval=interval,
        )
        if outcome is not None:
            return outcome
        attempt += 1

    return _expired_resolution(budget)


__all__ = [
    "IMAGE",
    "IMAGE_LOCATOR",
    "PROMPT",
    "SPATIAL_MODE",
    "SUCCESS",
    "WIDGET",
    "ShumeiPage",
    "has_shumei_widget",
    "solve_shumei",
]
