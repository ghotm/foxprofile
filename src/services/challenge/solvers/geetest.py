"""GeeTest 滑块求解器（驱动层）。

识别算法在 :mod:`geetest_image`（纯 Pillow、可离线单测）；这一层只负责"看页面、点
按钮、拖滑块"，对应 ``trawl/packages/tiers/src/solvers/geetest.ts`` 的
``solveGeetestSlide``（``:42-138``）。**不写回 token、不判断是否真的通过**——外层
统一复核；这里只把 widget 驱动到"它自己认为完成了"。

流程（括号里是源实现的语义）：

1. 挂载窗口（``:49-60``）：先判成功 → 找 ``VERIFY_BUTTON`` 并**只点一次** → 再找
   拼图节点。窗口 ``min(5s, 剩余预算)``。
2. 就绪窗口（``:64-80``）：``image`` / ``piece`` / ``handle`` 三个盒子都在，且连续
   两次采样每个字段差 <0.5px。弹窗有入场动画，只采样一次会拿到过时的几何。
3. 取图三级降级（``:83-98``）：页内 canvas ``toDataURL`` → ``page.request.get`` +
   按 CSS 尺寸 resize → ``page.screenshot(scale="css")`` + 缺口分析。
4. 再读一次几何（``:86-89``）：取图期间弹窗可能还在动，拖动距离必须用最新盒子。
5. 拖动（``:102-112``）：``move(手柄中心)`` → ``down`` → ``move(起点+距离, steps=1)``
   → ``up``（``finally``）。``steps=1`` 是刻意的：Camoufox 的 ``humanize`` 会给每个
   ``move`` 补轨迹，细分反而重复播放动画（源注释 ``:108``）。不自己加抖动。
6. 结果窗口（``:114-124``）``min(4s, 剩余预算)``、每 200ms：成功 → ``ok``；
   ``.geetest_result_tips`` 命中 ``/try again|failed|incorrect/i`` → 提前 break。
7. 重试（``:125-131``）：还有次数且找得到 ``.geetest_refresh/.gt_refresh_button`` →
   点它、等 ``refresh_settle_ms`` 换新题；否则 ``captcha-required``。

与源的**有意偏差**（详见 task-2 报告）：

* 截图兜底显式 ``scale="css"``，并按 CSS 盒子尺寸 resize 后再分析。源 ``:221``
  没传 ``scale``，DPR=2 时按 ``round(box.width)`` 的行宽索引 2 倍缓冲，静默给出垃圾值。
* 成功判据读成 ``{"verified": bool}``（源是裸 bool），判据本身逐字照抄 ``:326-334``。
* 截图路径的锚点用 ``piece.x`` 而不是 ``handle.x``（源 ``:304``），与纹理匹配路径
  共用同一个公式；两者在滑块贴左时数值相同，但语义上只有拼图块才是"起点"。
* 刷新按钮用 ``visibleBox`` + ``mouse.click(中心)``（与源 ``:127-129`` 一致），因此
  ``locator`` 只用于读 ``.geetest_result_tips`` 的文本。
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import io
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from PIL import Image

from src.core.logging import get_logger
from src.services.challenge.budget import Budget
from src.services.challenge.solvers.geetest_image import find_geetest_notch, match_geetest_piece
from src.services.challenge.types import Resolution
from src.services.challenge.waiters.base import elapsed_ms

logger = get_logger("challenge.solver.geetest")

# ------------------------------------------------------------------ 选择器
#
# 与 ``geetest.ts:13-25`` 逐字一致（顺序也一致：comma 选择器按 DOM 顺序解析）。

# ``geetest.ts:13-20``：v4 入口。刻意不写 ``[class*="geetest_btn"]``——它也会命中
# 按钮里的图标 SVG。
VERIFY_BUTTON = ", ".join(
    [
        'div[aria-label="Click to verify"]',
        "div.geetest_btn_click",
        ".geetest_btn_click",
        ".geetest_wind_style",
        ".geetest_radar_tip",
        ".gt_ajax_tip",
    ]
)

# ``geetest.ts:23``：v3 手柄（v4 用滑块内的按钮）。
DRAG_HANDLE_V3 = ".geetest_slider_button, .gt_slider_knob"

# ``geetest.ts:24``：挑战图（v4 用 ``.geetest_bg``，v3 是 ``.gt_cut_bg``）。
PUZZLE_IMAGE = ".geetest_bg, .geetest_canvas_bg, .gt_cut_bg"

# ``geetest.ts:25``：判断"页面上有没有 GeeTest"的入口集合。
WIDGET_ENTRY = f"{VERIFY_BUTTON}, {PUZZLE_IMAGE}"

# ``geetest.ts:69``：拼图块。
PIECE_IMAGE = ".geetest_slice, .geetest_canvas_slice, .gt_slice"

# ``geetest.ts:70``：拖动手柄。
HANDLE = f"{DRAG_HANDLE_V3}, .geetest_slider .geetest_btn"

# ``geetest.ts:95``：轨道（决定"图像像素 → 页面像素"的比例）。
TRACK = ".geetest_slider, .geetest_slider_track, .gt_slider"

# ``geetest.ts:127``：刷新按钮（换一道题）。
REFRESH = ".geetest_refresh, .gt_refresh_button"

# ``geetest.ts:118``：答错提示。
RESULT_TIPS = ".geetest_result_tips"

# ``geetest.ts:330``：成功态节点。必须是**可见**的——markup 里常驻的图标不算。
SUCCESS = (
    ".geetest_captcha.geetest_lock_success, .geetest_holder.geetest_success, "
    ".gt_success, .geetest_success_radar_tip"
)

# ------------------------------------------------------------------ 时间与几何常量

_DISCOVERY_MS = 5_000  # ``geetest.ts:50``：等 widget 挂上
_READY_MS = 5_000  # ``geetest.ts:64``：等三个盒子稳定
_IMAGE_TIMEOUT_MS = 2_500  # ``geetest.ts:83``：页内取图的总超时
_RESULT_WINDOW_MS = 4_000  # ``geetest.ts:114``：等结果
_RESULT_POLL_MS = 200  # ``geetest.ts:123``
_WIDGET_POLL_MS = 150  # ``has_geetest_slide`` 的轮询间隔（源用 waitForSelector）
_STABLE_PX = 0.5  # ``geetest.ts:74``：连续两次采样的稳定阈值
_TRACK_SLACK_PX = 2.0  # ``geetest.ts:98``：超轨道判定的容差
_WIDGET_MAX_PIXELS = 1_000_000  # ``geetest.ts:154``：取图的面积上限

# ``geetest.ts:122``：只有这三类文案才算"这一轮失败了"。
_FAILURE_RE = re.compile(r"try again|failed|incorrect", re.IGNORECASE)

_DATA_URL_RE = re.compile(r"^data:image/[\w.+-]+;base64,(.*)$", re.DOTALL)


# ------------------------------------------------------------------ 页面契约


class GeetestMouse(Protocol):
    """``page.mouse`` 上求解器用到的四个方法（Playwright 同名同签名）。"""

    async def move(self, x: float, y: float, steps: int = 1) -> None: ...

    async def down(self) -> None: ...

    async def up(self) -> None: ...

    async def click(self, x: float, y: float, **kwargs: Any) -> None: ...


class GeetestPage(Protocol):
    """只声明求解器真正用到的能力；测试用 fake page，不 import playwright。"""

    mouse: GeetestMouse

    async def evaluate(self, expression: str, arg: object = None) -> object: ...

    async def screenshot(self, **kwargs: object) -> bytes: ...

    def locator(self, selector: str) -> Any: ...


# ------------------------------------------------------------------ JS 探针
#
# 每个脚本都带 ``/* foxprofile:challenge:geetest-* */`` 标记：既方便线上调试时在
# devtools 里搜到，也让 fake page 能稳定分派。

# ``geetest.ts:32-37``：第一个"看得见"的匹配元素（宽高 > 0 且 visibility 可见）。
_BOX_JS = """
(selector) => {
  /* foxprofile:challenge:geetest-box */
  for (const el of document.querySelectorAll(selector)) {
    const box = el.getBoundingClientRect();
    if (box.width > 0 && box.height > 0 && getComputedStyle(el).visibility !== "hidden") {
      return { x: box.x, y: box.y, width: box.width, height: box.height };
    }
  }
  return null;
}
"""

# ``geetest.ts:326-334``：判据逐字照抄（可见 + 可见性），只把返回值包成对象，
# 便于和"页面抛错"区分（两者都判否，但日志里能看出是哪种）。
_SUCCESS_JS = """
() => {
  /* foxprofile:challenge:geetest-success */
  const verified = Array.from(
    document.querySelectorAll(
      ".geetest_captcha.geetest_lock_success, .geetest_holder.geetest_success, " +
        ".gt_success, .geetest_success_radar_tip",
    ),
  ).some((el) => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== "hidden");
  return { verified };
}
"""

# ``geetest.ts:339-348``：可见的入口，或页面里有 SDK 初始化迹象。
_WIDGET_JS = """
(selector) => {
  /* foxprofile:challenge:geetest-widget */
  const visible = Array.from(document.querySelectorAll(selector)).some((el) => {
    const box = el.getBoundingClientRect();
    return box.width > 0 && box.height > 0 && getComputedStyle(el).visibility !== "hidden";
  });
  const initializing = Array.from(document.scripts).some(
    (script) => /geetest/i.test(script.src) || /\\binitGeetest(?:4)?\\s*\\(/.test(script.textContent ?? ""),
  );
  return { visible, initializing };
}
"""

# ``geetest.ts:143-202``：主路径取图。与源的区别是只回传 base64 而不是百万级的
# RGBA 数字数组（同样的像素，过 Juggler 便宜两个数量级）。
#
# 三级降级的第一、二级共用这一次探针：
#   * ``bg``/``piece`` 是 ``canvas.toDataURL`` 的结果——画布按 **CSS 尺寸**重绘，
#     所以像素与 ``top``（CSS px）天然同尺度；
#   * ``bgUrl``/``pieceUrl`` 留着给第二级 ``page.request.get`` 用。跨域图没有 CORS
#     头时 ``toDataURL`` 会抛 SecurityError（源靠 ``crossOrigin="anonymous"`` +
#     ``getImageData`` 抛错静默降级，见 ``:190-192``），此时 URL 仍可下载。
_IMAGES_JS = """
async (timeoutMs) => {
  /* foxprofile:challenge:geetest-images */
  const bg = document.querySelector(".geetest_bg");
  const piece = document.querySelector(".geetest_slice_bg");
  if (!bg || !piece) return null;
  const rect = bg.getBoundingClientRect();
  const tile = piece.getBoundingClientRect();
  if (
    rect.width < 1 ||
    rect.height < 1 ||
    tile.width < 1 ||
    tile.height < 1 ||
    rect.width * rect.height > 1000000
  ) {
    return null;
  }
  const urlOf = (el) => {
    const match = /^url\\(["']?(.*?)["']?\\)$/.exec(getComputedStyle(el).backgroundImage);
    return match ? match[1] : null;
  };
  const encode = (el, width, height) =>
    new Promise((resolve) => {
      const url = urlOf(el);
      if (!url) {
        resolve(null);
        return;
      }
      let settled = false;
      let timer;
      const finish = (value) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        img.onload = null;
        img.onerror = null;
        resolve(value);
      };
      const img = new Image();
      timer = setTimeout(() => finish(null), timeoutMs);
      img.crossOrigin = "anonymous";
      img.onerror = () => finish(null);
      img.onload = () => {
        try {
          const canvas = document.createElement("canvas");
          canvas.width = Math.round(width);
          canvas.height = Math.round(height);
          const ctx = canvas.getContext("2d");
          if (!ctx) {
            finish(null);
            return;
          }
          ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
          // 画布被跨域图污染时这里抛 SecurityError → 落到第二级。
          ctx.getImageData(0, 0, 1, 1);
          finish(canvas.toDataURL("image/png"));
        } catch (e) {
          finish(null);
        }
      };
      // 浏览器加载才能沿用 context 的代理与出站策略（源注释 ``:194``）。
      img.src = url;
    });
  const [background, image] = await Promise.all([
    encode(bg, rect.width, rect.height),
    encode(piece, tile.width, tile.height),
  ]);
  return {
    bg: background,
    piece: image,
    bgUrl: urlOf(bg),
    pieceUrl: urlOf(piece),
    top: Math.round(tile.y - rect.y),
  };
}
"""


# ------------------------------------------------------------------ 小工具


@dataclass(frozen=True, slots=True)
class _Box:
    """页面坐标里的矩形（CSS px），字段与 ``getBoundingClientRect`` 一致。"""

    x: float
    y: float
    width: float
    height: float

    @property
    def center_x(self) -> float:
        return self.x + self.width / 2

    @property
    def center_y(self) -> float:
        return self.y + self.height / 2


@dataclass(frozen=True, slots=True)
class _Images:
    """一次取图的结果：背景、带 alpha 的拼图块、以及拼图块相对背景的纵向偏移。"""

    background: Image.Image
    piece: Image.Image
    top: int


async def _evaluate(page: GeetestPage, expression: str, arg: object = None) -> object | None:
    """``page.evaluate`` 的安静版本：导航/脚本异常一律当作 ``None``。

    这里所有脚本都只读 DOM / canvas，不碰页面 JS 对象，所以不加 ``mw:`` 前缀；
    隔离世界读 DOM 与主世界没有区别。
    """
    try:
        return await page.evaluate(expression, arg)
    except Exception as error:  # noqa: BLE001 - 源实现处处 .catch(() => {})
        logger.debug("evaluate 失败，按『页面里没有』处理：%s", error)
        return None


def _as_box(payload: object) -> _Box | None:
    """把 JS 返回的 ``{x,y,width,height}`` 收成 :class:`_Box`；畸形/缺失给 ``None``。"""
    if not isinstance(payload, Mapping):
        return None
    values: list[float] = []
    for key in ("x", "y", "width", "height"):
        value = payload.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        if not math.isfinite(value):
            return None
        values.append(float(value))
    return _Box(*values)


async def _visible_box(page: GeetestPage, selector: str) -> _Box | None:
    """``geetest.ts:29-40``：第一个可见匹配元素的盒子。"""
    return _as_box(await _evaluate(page, _BOX_JS, selector))


def _decode_image(raw: object) -> Image.Image | None:
    """PNG/JPEG 字节 → RGBA 图像。拼图块**必须**带 alpha，所以统一 RGBA。"""
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        return None
    try:
        image = Image.open(io.BytesIO(bytes(raw)))
        image.load()
        return image.convert("RGBA")
    except Exception as error:  # noqa: BLE001 - 解码失败就是"这张图不能用"
        logger.debug("图像解码失败：%s", error)
        return None


def _decode_data_url(value: object) -> Image.Image | None:
    """``data:image/png;base64,...`` → RGBA 图像。"""
    if not isinstance(value, str):
        return None
    match = _DATA_URL_RE.match(value)
    if match is None:
        return None
    try:
        raw = base64.b64decode(match.group(1))
    except (binascii.Error, ValueError) as error:
        logger.debug("data URL 解码失败：%s", error)
        return None
    return _decode_image(raw)


def _fit_to_box(image: Image.Image, width: float, height: float) -> Image.Image:
    """把图像缩放到 CSS 盒子尺寸（已经是目标尺寸就原样返回）。

    DPR≠1 时截图/原始资源比 CSS 盒子大，``top`` 与缺口位置都是 CSS px，必须先归一到
    同一尺度。源 ``geetest.ts:221`` 缺 ``scale="css"``，DPR=2 时正是靠这一步静默出错。
    """
    target = (max(1, round(width)), max(1, round(height)))
    if image.size == target:
        return image
    return image.resize(target, Image.Resampling.LANCZOS)


def _top_of(payload: Mapping[str, Any], image: _Box, piece: _Box) -> int:
    """拼图块相对背景的纵向偏移（``geetest.ts:201`` 的 ``Math.round(tile.y - rect.y)``）。"""
    value = payload.get("top")
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return round(value)
    return round(piece.y - image.y)


def _is_stable(previous: tuple[_Box, _Box, _Box], current: tuple[_Box, _Box, _Box]) -> bool:
    """``geetest.ts:73-75``：三个盒子的每个字段都差 <0.5px 才算稳定。"""
    for old, new in zip(previous, current, strict=True):
        if (
            abs(old.x - new.x) >= _STABLE_PX
            or abs(old.y - new.y) >= _STABLE_PX
            or abs(old.width - new.width) >= _STABLE_PX
            or abs(old.height - new.height) >= _STABLE_PX
        ):
            return False
    return True


def _page_gap(image: _Box, piece: _Box, offset: float, image_width: int) -> float:
    """图像空间的偏移 → 页面空间的缺口距离（未乘轨道比例）。

    ``geetest.ts:91-94``：``image.x + match * image.width / bgImageWidth - piece.x``。
    ``offset`` 在两条路径上是同一个语义的"块左上角"：

    * 纹理匹配返回背景图里的块左上角 x；
    * :func:`find_geetest_notch` 返回**已经减过 pieceHalfW** 的左上角 x。

    截图的 ``image_width`` 是分析用的图宽（已归一到 CSS 尺寸），所以缩放因子在数值
    上是 1；保留它是为了在 resize 有 ±1px 取整时仍然量纲正确。
    """
    return image.x + offset * image.width / image_width - piece.x


# ------------------------------------------------------------------ 取图（三级降级）


async def _download(page: GeetestPage, url: str) -> Image.Image | None:
    """``page.request.get(url)`` → 图像；共享 context 的 cookie/代理。"""
    request = getattr(page, "request", None)
    if request is None:
        return None
    try:
        response = await request.get(url)
        raw = await response.body()
    except Exception as error:  # noqa: BLE001 - 拿不到就降级
        logger.debug("page.request.get 失败（%s）：%s", url, error)
        return None
    return _decode_image(raw)


async def _read_images(
    page: GeetestPage,
    budget: Budget,
    *,
    image: _Box,
    piece: _Box,
) -> _Images | None:
    """前两级取图；都不行返回 ``None``，由截图缺口兜底接住。

    1. 页内 canvas ``toDataURL``（``geetest.ts:143-202`` 的等价物）；
    2. ``page.request.get(bgUrl/pieceUrl)`` + resize 到 CSS 尺寸（测绘报告 §2.1 建议）。
    """
    timeout_ms = max(1, min(_IMAGE_TIMEOUT_MS, budget.remaining()))
    payload = await _evaluate(page, _IMAGES_JS, timeout_ms)
    if not isinstance(payload, Mapping):
        logger.debug("页内取图探针无结果（没有 .geetest_bg/.geetest_slice_bg）")
        return None

    top = _top_of(payload, image, piece)
    background = _decode_data_url(payload.get("bg"))
    tile = _decode_data_url(payload.get("piece"))
    if background is not None and tile is not None:
        logger.debug("取图：页内 canvas（%dx%d / %dx%d）", *background.size, *tile.size)
        return _Images(background, tile, top)

    bg_url = payload.get("bgUrl")
    piece_url = payload.get("pieceUrl")
    if isinstance(bg_url, str) and isinstance(piece_url, str) and bg_url and piece_url:
        downloaded_bg = await _download(page, bg_url)
        downloaded_piece = await _download(page, piece_url)
        if downloaded_bg is not None and downloaded_piece is not None:
            # 原始资源可能是 2x：先按 CSS 盒子归一，``top`` 才是对的尺度。
            background = _fit_to_box(downloaded_bg, image.width, image.height)
            tile = _fit_to_box(downloaded_piece, piece.width, piece.height)
            logger.debug("取图：page.request.get + resize 到 CSS 尺寸（%dx%d）", *background.size)
            return _Images(background, tile, top)

    logger.debug('取图：canvas 与 request.get 都失败，改用 scale="css" 截图找缺口')
    return None


async def _screenshot_gap(page: GeetestPage, image: _Box, piece: _Box) -> float | None:
    """第三级：截挑战图、按列亮度找缺口，返回页面空间的 gap。

    与源 ``geetest.ts:206-309`` 的两处关键差别：显式 ``scale="css"``（DPR 坑），以及
    缺失时按盒子取整而非 ``round(box.width)`` 索引（由 :func:`_fit_to_box` 保证）。
    """
    clip = {"x": image.x, "y": image.y, "width": image.width, "height": image.height}
    try:
        raw = await page.screenshot(clip=clip, scale="css")
    except Exception as error:  # noqa: BLE001 - 截不到图就交回上层
        logger.debug("截图兜底失败：%s", error)
        return None
    crop = _decode_image(raw)
    if crop is None:
        return None
    # 显式 scale="css" 之后一般已经相等；这里仍然兜一层，避免某些实现忽略该参数。
    fitted = _fit_to_box(crop, image.width, image.height)
    notch = find_geetest_notch(fitted, piece.width / 2)
    if notch is None:
        logger.debug("缺口分析没找到暗列/强边缘")
        return None
    logger.debug("取图：截图缺口兜底，notch=%d（%dx%d）", notch, *fitted.size)
    return _page_gap(image, piece, notch, fitted.width)


async def _drag_distance(
    page: GeetestPage,
    budget: Budget,
    *,
    images: _Images | None,
    image: _Box,
    piece: _Box,
    handle: _Box,
) -> float | None:
    """算出这一轮要拖多少页面像素；非法几何给 ``None``（调用方 ``continue``）。

    ``geetest.ts:91-98``：先算 gap（图像空间 → 页面空间），再乘轨道比例
    ``(track.width - handle.width) / (image.width - piece.width)``，最后做合法性检查。
    """
    gap: float | None = None
    if images is not None:
        offset = match_geetest_piece(images.background, images.piece, images.top)
        if offset is not None:
            gap = _page_gap(image, piece, float(offset), images.background.width)
    if gap is None:
        gap = await _screenshot_gap(page, image, piece)
    if gap is None:
        logger.debug("两条取图路径都没给出缺口位置")
        return None

    track = await _visible_box(page, TRACK)
    ratio = 1.0
    if track is not None:
        denominator = image.width - piece.width
        if denominator <= 0:
            logger.debug("几何非法：背景宽 %.1f ≤ 拼图块宽 %.1f", image.width, piece.width)
            return None
        ratio = (track.width - handle.width) / denominator

    distance = gap * ratio
    if not math.isfinite(distance) or distance <= 0:
        logger.debug("几何非法：gap=%.1f ratio=%.3f distance=%.1f", gap, ratio, distance)
        return None
    if track is not None and distance > track.width - handle.width + _TRACK_SLACK_PX:
        logger.debug(
            "几何非法：distance=%.1f 超过轨道余量 %.1f", distance, track.width - handle.width
        )
        return None
    logger.debug(
        "拖动 %.1fpx（gap=%.1f ratio=%.3f，%s）", distance, gap, ratio, "纹理" if images else "截图"
    )
    return distance


# ------------------------------------------------------------------ 窗口


async def _mount(page: GeetestPage, budget: Budget, interval: int) -> bool:
    """挂载窗口（``geetest.ts:50-60``）。返回 ``True`` 表示过程中已经通过。"""
    limit_ms = min(_DISCOVERY_MS, budget.remaining())
    started_ms = elapsed_ms(budget)
    while not budget.expired():
        if await is_geetest_solved(page):
            return True
        verify = await _visible_box(page, VERIFY_BUTTON)
        if verify is not None:
            # ``:55``：只点一次。点完就进就绪窗口，不再等它自己弹开。
            await page.mouse.click(verify.center_x, verify.center_y)
            logger.debug("已点击 GeeTest 验证按钮")
            return False
        if await _visible_box(page, PUZZLE_IMAGE) is not None:
            return False
        spent_ms = elapsed_ms(budget) - started_ms
        if spent_ms >= limit_ms:
            return False
        await budget.sleep(min(interval, limit_ms - spent_ms))
    return False


async def _await_geometry(
    page: GeetestPage, budget: Budget, interval: int
) -> tuple[_Box, _Box, _Box] | None:
    """就绪窗口（``geetest.ts:64-80``）：三个盒子连续两次采样稳定。"""
    limit_ms = min(_READY_MS, budget.remaining())
    started_ms = elapsed_ms(budget)
    previous: tuple[_Box, _Box, _Box] | None = None
    while not budget.expired():
        if await is_geetest_solved(page):
            return None
        image = await _visible_box(page, PUZZLE_IMAGE)
        piece = await _visible_box(page, PIECE_IMAGE)
        handle = await _visible_box(page, HANDLE)
        if image is not None and piece is not None and handle is not None:
            current = (image, piece, handle)
            if previous is not None and _is_stable(previous, current):
                return current
            previous = current
        spent_ms = elapsed_ms(budget) - started_ms
        if spent_ms >= limit_ms:
            return None
        await budget.sleep(min(interval, limit_ms - spent_ms))
    return None


async def _result_tips(page: GeetestPage) -> str:
    """读 ``.geetest_result_tips`` 的文本（``geetest.ts:117-121``，超时 200ms）。"""
    try:
        locator = page.locator(RESULT_TIPS)
        text = await locator.first.text_content(timeout=200)
    except Exception:  # noqa: BLE001 - 提示元素缺席/被拆掉都等于"没有失败提示"
        return ""
    return text if isinstance(text, str) else ""


async def _await_result(page: GeetestPage, budget: Budget) -> bool:
    """结果窗口（``geetest.ts:114-124``）：成功立刻返回，失败文案提前结束等待。"""
    limit_ms = min(_RESULT_WINDOW_MS, budget.remaining())
    started_ms = elapsed_ms(budget)
    while not budget.expired():
        if await is_geetest_solved(page):
            return True
        if _FAILURE_RE.search(await _result_tips(page)):
            logger.debug("结果提示为失败，准备重试")
            return False
        spent_ms = elapsed_ms(budget) - started_ms
        if spent_ms >= limit_ms:
            return False
        await budget.sleep(min(_RESULT_POLL_MS, limit_ms - spent_ms))
    return False


# ------------------------------------------------------------------ 公共 API


async def is_geetest_solved(page: GeetestPage) -> bool:
    """``geetest.ts:323-335``：存在**可见**的成功节点才算通过。

    隐藏的弹窗可能意味着失败、重置或被关掉；SDK 的 markup 里也常驻成功图标，所以
    只能看"可见"，不能看"存在"（源注释 ``:324-325``）。页面读不到时判否。
    """
    payload = await _evaluate(page, _SUCCESS_JS)
    return isinstance(payload, Mapping) and bool(payload.get("verified"))


async def has_geetest_slide(page: GeetestPage, budget: Budget, *, discover_ms: int = 5_000) -> bool:
    """``geetest.ts:337-357``：页面上是否（可能）有 GeeTest 滑块。

    看到可见入口/拼图就立刻为真；页面里**只有** ``initGeetest`` 或 geetest 脚本时，
    在 ``min(discover_ms, 剩余预算)`` 内等 SDK 把 widget 挂上（源用
    ``waitForSelector``，这里用轮询，避免给页面契约再加一个方法）。文档里的链接、
    正文提到 geetest 都不算——那样会把普通页面拖进 solver（源注释 ``:351``）。
    """
    if budget.expired():
        return False
    payload = await _evaluate(page, _WIDGET_JS, WIDGET_ENTRY)
    state = payload if isinstance(payload, Mapping) else None
    if state is not None and state.get("visible"):
        return True
    if state is None or not state.get("initializing"):
        return False

    limit_ms = min(max(0, int(discover_ms)), budget.remaining())
    started_ms = elapsed_ms(budget)
    while not budget.expired():
        spent_ms = elapsed_ms(budget) - started_ms
        if spent_ms >= limit_ms:
            return False
        await budget.sleep(min(_WIDGET_POLL_MS, limit_ms - spent_ms))
        if await _visible_box(page, WIDGET_ENTRY) is not None:
            return True
    return False


async def solve_geetest(
    page: GeetestPage,
    budget: Budget,
    *,
    max_attempts: int = 3,
    poll_ms: int = 150,
    refresh_settle_ms: int = 1_000,
) -> Resolution:
    """驱动 GeeTest 滑块，返回 ``ok`` / ``captcha-required`` / ``timeout``。

    * ``ok``：成功节点可见（``geetest.ts:326-334``）；
    * ``captcha-required``：几何缺失（``:81,:90``）、答错且没有刷新钮（``:127-128``），
      或尝试次数用尽。这些是"人工来更快"的情况，不空转剩余预算；
    * ``timeout``：预算耗尽（含拖动前就耗尽、结果窗口被预算截断）。此时不再点刷新。
    """
    if budget.expired():
        return "timeout"
    interval = max(1, int(poll_ms))
    attempts = max(1, int(max_attempts))
    try:
        return await _solve(
            page,
            budget,
            interval=interval,
            attempts=attempts,
            refresh_settle_ms=max(0, int(refresh_settle_ms)),
        )
    except Exception as error:  # noqa: BLE001 - 源 ``:134-137`` 的 catch-all
        logger.debug("GeeTest 求解异常，交回外层：%s", error)
        return "timeout" if budget.expired() else "captcha-required"


async def _solve(
    page: GeetestPage,
    budget: Budget,
    *,
    interval: int,
    attempts: int,
    refresh_settle_ms: int,
) -> Resolution:
    if await is_geetest_solved(page):
        return "ok"
    if await _mount(page, budget, interval):
        return "ok"

    attempt = 0
    while attempt < attempts and not budget.expired():
        boxes = await _await_geometry(page, budget, interval)
        if boxes is None:
            # 就绪窗口可能是"已经通过"结束的：补一次判据，别把成功报成放弃。
            if await is_geetest_solved(page):
                return "ok"
            # 窗口被预算截断时是 timeout；页面确实没有几何才是 captcha-required。
            return "timeout" if budget.expired() else "captcha-required"
        image, piece, handle = boxes

        images = await _read_images(page, budget, image=image, piece=piece)
        # ``:86-89``：取图期间弹窗还在动，输入坐标必须用最新几何。
        live_image = await _visible_box(page, PUZZLE_IMAGE)
        live_piece = await _visible_box(page, PIECE_IMAGE)
        live_handle = await _visible_box(page, HANDLE)
        if live_image is None or live_piece is None or live_handle is None:
            return "timeout" if budget.expired() else "captcha-required"
        image, piece, handle = live_image, live_piece, live_handle

        distance = await _drag_distance(
            page, budget, images=images, image=image, piece=piece, handle=handle
        )
        if distance is None:
            # ``:98 continue``：这一轮白烧，不刷新（刷新会换掉正在算的题）。
            attempt += 1
            continue

        start_x, start_y = handle.center_x, handle.center_y
        await page.mouse.move(start_x, start_y)
        await page.mouse.down()
        try:
            if budget.expired():
                logger.debug("拖动前预算耗尽")
                return "timeout"
            # ``:109``：steps=1。Camoufox 的 humanize 会补轨迹，细分反而重复动画。
            await page.mouse.move(start_x + distance, start_y, steps=1)
        finally:
            # ``:111``：无论移动成功与否都必须松开鼠标。
            with contextlib.suppress(Exception):
                await page.mouse.up()

        if await _await_result(page, budget):
            return "ok"

        attempt += 1
        if attempt >= attempts or budget.expired():
            break
        refresh = await _visible_box(page, REFRESH)
        if refresh is None:
            logger.debug("答错且没有刷新按钮，交回人工")
            return "captcha-required"
        # ``:129-130``：刷新会换题，下一轮重新取图、重新算 gap。
        await page.mouse.click(refresh.center_x, refresh.center_y)
        await budget.sleep(min(refresh_settle_ms, budget.remaining()))

    return "timeout" if budget.expired() else "captcha-required"


__all__ = [
    "DRAG_HANDLE_V3",
    "HANDLE",
    "PIECE_IMAGE",
    "PUZZLE_IMAGE",
    "REFRESH",
    "RESULT_TIPS",
    "SUCCESS",
    "TRACK",
    "VERIFY_BUTTON",
    "WIDGET_ENTRY",
    "GeetestPage",
    "has_geetest_slide",
    "is_geetest_solved",
    "solve_geetest",
]
