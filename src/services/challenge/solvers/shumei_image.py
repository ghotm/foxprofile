"""数美 ``spatial_select`` 点选验证码的纯函数识别（移植自
``trawl/packages/tiers/src/solvers/shumeiImage.ts``）。

源的题型表很窄，这里照抄：**只认"提示语指定的那一种颜色里、面积最小的物体"**，
点它 bbox 的中心。最大、两色、"按顺序点 N 个"、图标点选一律返回 ``None``，交回
上层（``shumei.ts:171-172`` 的注释也是这个意思：其它空间指令需要另一套分类器）。

本模块不碰 ``page``，输入是截图像素（PIL 图像）+ 提示语，输出只有数据类
:class:`ShumeiTarget`；坐标一律在**图像（解码像素）空间**，换算到元素 CSS 坐标
是调用方的事（源 ``shumei.ts:117``：``bx * current.width / decoded.width``）。

源算法里"看起来该用 numpy"的只有连通域，但前景通常几百到几千像素，在**前景索引
集合上**做 BFS 就够快（300×150 约 10ms），不必为此引入一个 40MB 的依赖。
"""

from __future__ import annotations

import math
import re
from collections import deque
from dataclasses import dataclass

from PIL import Image, ImageChops, ImageFilter

# 源:shumeiImage.ts:2：截图尺寸上限（512×512），超过就不解码/不分析。
MAX_SHUMEI_PIXELS = 262_144

# 源:shumeiImage.ts:1,3-9：4 个色相中心（hub）对应的颜色名与命中词。一个颜色组
# 命中即算命中该色，但整个提示语只允许命中一组（"红色和蓝色"这种多色题直接放弃）。
_HUB_NAMES = ("红", "黄", "绿", "蓝")
_COLOR_WORDS: dict[str, tuple[str, ...]] = {
    "红": ("红",),
    "黄": ("黄", "橙"),
    "绿": ("绿", "青"),
    "蓝": ("蓝", "紫"),
}

# 源:shumeiImage.ts:1,38-50：``nearestHub`` 是环形最近邻，等价于以相邻 hub 中点
# 为界的 Voronoi 划分。hub 是 0°/38°/125°/208°，中点 19°/81.5°/166.5°/284°；换算到
# Pillow 的 8bit H 通道（``h°/360×255``）就是 13 / 58 / 118 / 201。红色横跨 0°，
# 必须两段合并；各段两端都取闭区间，边界上 ±1/255 的像素归哪边与严格最近邻可能
# 不同，但源的门限本身就是启发式（实测夹具 0 差异）。
_HUE_WINDOWS: tuple[tuple[tuple[int, int], ...], ...] = (
    ((0, 13), (201, 255)),
    ((13, 58),),
    ((58, 118),),
    ((118, 201),),
)

# 源:shumeiImage.ts:171-172：只支持"最小"，且 ``\b`` 只对英文单词生效（中文不分词）。
_SMALLEST = re.compile(r"最小|\bsmallest\b", re.IGNORECASE)

# 源:shumeiImage.ts:177：alpha 门限与形态学核大小。
_MIN_ALPHA = 128
_CLOSE_KERNEL = 5

# 源:shumeiImage.ts:157：面积下限随图幅漂移（2× 截图会把阈值抬 4 倍）。
_MIN_BLOB_AREA = 12
_AREA_DIVISOR = 400

__all__ = ["MAX_SHUMEI_PIXELS", "ShumeiTarget", "analyze_click_captcha", "detect_target_color"]


@dataclass(frozen=True)
class ShumeiTarget:
    """一个候选色块（源 ``shumeiImage.ts:11-18`` 的 ``Blob``）。

    ``cx/cy`` 是质心，``bx/by`` 是 bbox 中心——**源点的是 bbox 中心**
    （``shumeiImage.ts:210-215`` + ``shumei.ts:117``），因为畸形色块的质心可能落在
    形状外面。两个都留着是为了诊断日志能看出二者差多少。
    """

    color: str
    area: int
    cx: float
    cy: float
    bx: float
    by: float


def _round_half_up(value: float) -> int:
    """按 JS ``Math.round`` 的语义取整（.5 向上）。

    Python 内建 ``round`` 是银行家舍入：``round(112.5) == 112``，而源
    ``Math.round(112.5) == 113``。面积阈值和色相边界都靠这个差值决定，别用 ``round``。
    """
    return math.floor(value + 0.5)


def detect_target_color(prompt: str) -> str | None:
    """从提示语里解析目标颜色名，命中组必须**恰好一个**（源 ``:52-56``）。

    颜色组是"归并"的：黄/橙都算黄，绿/青都算绿，蓝/紫都算蓝，红只算红。所以
    "点击红色和蓝色物体"会同时命中两组 → ``None``，而不是猜一个。
    """
    matched = [
        name for name, words in _COLOR_WORDS.items() if any(word in prompt for word in words)
    ]
    return matched[0] if len(matched) == 1 else None


def _threshold_mask(channel: Image.Image, cutoff: int) -> Image.Image:
    """二值化单通道：``>= cutoff`` 为 255，否则 0。"""

    def apply(value: int, limit: int = cutoff) -> int:
        return 255 if value >= limit else 0

    return channel.point(apply)


def _color_mask(image: Image.Image, color_index: int, s_min: float, v_min: float) -> Image.Image:
    """按色相窗口 + 饱和度/亮度/alpha 门限生成 0/255 掩码（源 ``:173-178``）。

    逐像素调 ``colorsys.rgb_to_hsv`` 是 45,000 次 Python 调用；Pillow 的
    ``convert("HSV")`` 是同一套 HSV（H 按 360°→255 量化），再用 ``point`` 做阈值，
    比较交给 C，最后用 ``ImageChops.multiply`` 合并三个门限。实测与直译版逐像素
    差异 0（见报告）。
    """
    rgba = image.convert("RGBA")
    hue, saturation, value = rgba.convert("HSV").split()

    def band(low: int, high: int) -> Image.Image:
        return hue.point(lambda p, low=low, high=high: 255 if low <= p <= high else 0)

    windows = _HUE_WINDOWS[color_index]
    mask = band(*windows[0])
    for low, high in windows[1:]:
        # 红色是两段（0° 两侧），用 lighter 取并集；其它颜色只有一段。
        mask = ImageChops.lighter(mask, band(low, high))

    mask = ImageChops.multiply(mask, _threshold_mask(saturation, _round_half_up(s_min * 255)))
    mask = ImageChops.multiply(mask, _threshold_mask(value, _round_half_up(v_min * 255)))
    return ImageChops.multiply(mask, _threshold_mask(rgba.getchannel("A"), _MIN_ALPHA))


def _blobs(mask: Image.Image, color: str, min_area: int) -> list[ShumeiTarget]:
    """在前景像素上做 4 邻接连通域标记，按面积升序返回（源 ``:58-101,180-215``）。

    为什么只在前景上 BFS：掩码绝大多数是背景，全图 BFS 要遍历 ``w*h`` 个像素并
    维护等大的 labels 数组；前景通常只有几百到几千个点，从 ``mask.tobytes()`` 里
    挑出非零点再扩邻居，工作量和"有色区域"成正比。起始点按索引升序（= 栅格顺序），
    这样面积相同的块也有确定的选择，和源 ``Map`` 的插入顺序一致。

    4 邻接要手动挡行的左右回绕：``i-1`` 在第 0 列会跑到上一行末尾。
    """
    width, height = mask.size
    data = mask.tobytes()
    foreground = {index for index, value in enumerate(data) if value}
    visited: set[int] = set()
    found: list[ShumeiTarget] = []

    for start in sorted(foreground):
        if start in visited:
            continue
        visited.add(start)
        queue = deque([start])
        area = 0
        sum_x = 0
        sum_y = 0
        x0 = x1 = start % width
        y0 = y1 = start // width
        while queue:
            index = queue.popleft()
            x = index % width
            y = index // width
            area += 1
            sum_x += x
            sum_y += y
            x0 = min(x0, x)
            x1 = max(x1, x)
            y0 = min(y0, y)
            y1 = max(y1, y)
            if x > 0:
                neighbour = index - 1
                if neighbour in foreground and neighbour not in visited:
                    visited.add(neighbour)
                    queue.append(neighbour)
            if x + 1 < width:
                neighbour = index + 1
                if neighbour in foreground and neighbour not in visited:
                    visited.add(neighbour)
                    queue.append(neighbour)
            if y > 0:
                neighbour = index - width
                if neighbour in foreground and neighbour not in visited:
                    visited.add(neighbour)
                    queue.append(neighbour)
            if y + 1 < height:
                neighbour = index + width
                if neighbour in foreground and neighbour not in visited:
                    visited.add(neighbour)
                    queue.append(neighbour)

        if area < min_area:
            continue
        found.append(
            ShumeiTarget(
                color=color,
                area=area,
                cx=sum_x / area,
                cy=sum_y / area,
                bx=(x0 + x1) / 2,
                by=(y0 + y1) / 2,
            )
        )

    found.sort(key=lambda blob: blob.area)
    return found


def analyze_click_captcha(
    image: Image.Image,
    prompt: str,
    *,
    s_min: float = 0.35,
    v_min: float = 0.1,
    min_area: int | None = None,
) -> ShumeiTarget | None:
    """找出"提示语指定颜色里面积最小的色块"，返回 bbox 中心；不支持/找不到给 ``None``。

    对应源 ``shumeiImage.ts:150-216``。返回 ``None`` 的情形（都已覆盖测试）：

    * 提示语里没有颜色组，或同时出现两组颜色（``:52-56``）；
    * 提示语不含"最小 / smallest"（``:171-172``，其它空间指令需要别的分类器）；
    * 图幅非法或超过 :data:`MAX_SHUMEI_PIXELS`（``:161-170``）；
    * 没有面积 ≥ ``min_area`` 的连通块（``:202-204``）——例如纯色图里全是干扰色。

    坐标是**图像像素**空间。若截图是 2× DPR 的（``scale`` 被忽略），这里得到的就是
    2 倍坐标，调用方要按 ``current.width / decoded.width`` 缩回去（源 ``shumei.ts:117``）。
    """
    width, height = image.size

    target_color = detect_target_color(prompt)
    if target_color is None:
        return None
    if width < 1 or height < 1 or width * height > MAX_SHUMEI_PIXELS:
        return None
    if _SMALLEST.search(prompt) is None:
        return None

    mask = _color_mask(image, _HUB_NAMES.index(target_color), s_min, v_min)
    # 源 ``:279``：先 5×5 膨胀再 5×5 腐蚀（闭运算），填掉描边/抗锯齿造成的一像素裂缝。
    # 源的越界按 0 处理，Pillow 按边缘扩展，只影响贴着画布边缘的块 ≤2px。
    closed = mask.filter(ImageFilter.MaxFilter(_CLOSE_KERNEL)).filter(
        ImageFilter.MinFilter(_CLOSE_KERNEL)
    )

    if min_area is None:
        min_area = max(_MIN_BLOB_AREA, _round_half_up(width * height / _AREA_DIVISOR))
    blobs = _blobs(closed, target_color, min_area)
    return blobs[0] if blobs else None
