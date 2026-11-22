"""GeeTest 滑块的两个**纯函数**图像算法（移植自 ``trawl/packages/tiers/src``）。

这一层不认识 ``page``、不 import playwright，只吃 PIL 图像、吐图像空间里的整数
偏移，因此可以完全离线单测（真实浏览器驱动在任务 2 的 ``solvers/geetest.py``）。

两条路径对应源里的主/兜底：

* :func:`match_geetest_piece` ← ``geetestImage.ts:10-51``。把拼图块当模板，在
  背景图``top`` 那一条水平行带上做 1 维归一化互相关（NCC），找"这块纹理是从背景
  哪个 x 切下来的"。这是 v4 的主路径。
* :func:`find_geetest_notch` ← ``geetest.ts:241-309``。v3 没有可读的图片 URL，
  只能截图，再按列平均亮度找缺口（最暗列）、退化为最强列边缘。精度差一个量级，
  只在取图失败时使用。

两者返回的都是**图像像素**空间的量，不是页面坐标：源在 ``geetest.ts:91-97`` 里
先按"读图时的 CSS 宽度"换算，再乘轨道比例搬到页面空间，那两步由调用方负责。
"""

from __future__ import annotations

import math

from PIL import Image, ImageChops

# 源:geetestImage.ts:13：这些上限是为了挡住畸形/恶意页面塞进来的超大图。
_MAX_BACKGROUND_PIXELS = 1_000_000
_MAX_PIECE_PIXELS = 100_000

# 源:geetestImage.ts:26-29：样本太少或模板几乎是纯色时，相关系数没有意义。
_MIN_SAMPLES = 20
_MIN_VARIANCE_PER_SAMPLE = 4

# 源:geetestImage.ts:31：低于 0.5 的"匹配"只是噪声，宁可不给答案。
_MIN_SCORE = 0.5

# 源:geetestImage.ts:19,22：采样步长与 alpha 腐蚀半径。
_SAMPLE_STEP = 2
_ALPHA_OPAQUE = 250

# 源:geetest.ts:244-246：左侧要跳过的拼图块区域、纵向参与统计的行带。
_NOTCH_SIDE_MARGIN = 30
_NOTCH_BAND_TOP = 0.15
_NOTCH_BAND_BOTTOM = 0.85

__all__ = ["find_geetest_notch", "match_geetest_piece"]


def _pixels(image: Image.Image) -> list[tuple[int, ...]]:
    """取全部像素值（RGBA 为 ``(r,g,b,a)``，``L`` 为整数）。

    Pillow 13 起 ``Image.getdata`` 被标记为将移除，新版本换成
    ``get_flattened_data``；requirements 允许 ``Pillow>=10``，所以两种都要能跑。
    """
    flattened = getattr(image, "get_flattened_data", None)
    return list(flattened() if flattened is not None else image.getdata())


def _luminance(r: int, g: int, b: int) -> float:
    """BT.601 亮度，源:geetestImage.ts:17-18。

    刻意不用 ``convert("L")``：它也按同一权重算，但会把结果取整成 8bit。差别只有
    <1 LSB，可 NCC 的分子分母都是浮点和，没必要为了省几行代码引入取整。
    """
    return 0.299 * r + 0.587 * g + 0.114 * b


def _row_luminance(image: Image.Image, y: int) -> list[float]:
    """预先算好一整行的亮度。"""
    return [_luminance(p[0], p[1], p[2]) for p in _pixels(image.crop((0, y, image.width, y + 1)))]


def match_geetest_piece(background: Image.Image, piece: Image.Image, top: int) -> int | None:
    """在背景图里找拼图块纹理的横向偏移（图像像素），找不到给 ``None``。

    对应 ``geetestImage.ts:10-51``：只做**水平**搜索，纵向固定在 ``top``（拼图块
    相对背景的纵向偏移，由调用方从 DOM 的 ``tile.y - rect.y`` 取整得到）。

    NCC 为什么对"缺口处的暗化叠色"不敏感：``score = cov / sqrt(var_t * var_bg)``
    里，背景整体乘一个增益 ``k`` 时 ``cov`` 与 ``var_bg`` 同乘 ``k`` / ``k²``，
    比值不变（``geetest.test.ts:26`` 就是把背景乘 0.6 后仍要求命中 93）。

    几个刻意的取舍：

    * 采样步长 2 + 3×3 邻域 alpha 腐蚀 2px（源 ``:19-25``）：拼图块的非矩形外框带
      抗锯齿和描边，这些像素不属于"纹理"，参与相关会把分数拉低。
    * 样本 <20 或模板方差 < 4×样本数（源 ``:26-29``）时返回 ``None``：纯色块和
      透明块没有纹理，任何位置都能"匹配"。
    * ``best_x`` 初值为 ``None``、``best_score`` 初值 0.5（源 ``:31,45``）：低于这个
      门槛就当作没找到，交回上层走截图兜底。

    源还检查 ``pixels.length`` 与 ``w*h*4`` 是否一致（``:14``）。这里图像自带尺寸，
    不存在的缓冲区长度自然不存在，这个分支在本层不可达，由"构造图像"的一方保证。
    """
    w, h = background.size
    pw, ph = piece.size
    if (
        w * h > _MAX_BACKGROUND_PIXELS
        or pw * ph > _MAX_PIECE_PIXELS
        or pw < 5
        or ph < 5
        or pw >= w
        or top < 0
        or top + ph > h
    ):
        return None

    tile = piece.convert("RGBA")
    tile_pixels = tile.load()

    samples: list[tuple[int, int, float]] = []
    for y in range(2, ph - 2, _SAMPLE_STEP):
        for x in range(2, pw - 2, _SAMPLE_STEP):
            opaque = True
            for dy in (-2, 0, 2):
                for dx in (-2, 0, 2):
                    if tile_pixels[x + dx, y + dy][3] < _ALPHA_OPAQUE:
                        opaque = False
                        break
                if not opaque:
                    break
            if not opaque:
                continue
            samples.append((x, y, _luminance(*tile_pixels[x, y][:3])))

    if len(samples) < _MIN_SAMPLES:
        return None
    count = len(samples)
    mean = sum(value for _, _, value in samples) / count
    variance = sum((value - mean) ** 2 for _, _, value in samples)
    if variance < count * _MIN_VARIANCE_PER_SAMPLE:
        return None

    # 内层循环是"候选列 × 样本数"次（真实尺寸约 270×480），每次都用 load() 取四元组
    # 太贵；把用到的背景行预先摊平成亮度列表，再把样本压成 (行, x, 去均值亮度)，
    # 内层只剩两次线性寻址。数值与源逐点取亮度完全一致。
    rows: dict[int, list[float]] = {}
    for _, y, _ in samples:
        if top + y not in rows:
            rows[top + y] = _row_luminance(background, top + y)
    prepared = [(rows[top + y], x, value - mean) for x, y, value in samples]

    best_score = _MIN_SCORE
    best_x: int | None = None
    start = max(5, pw // 2)
    for candidate in range(start, w - pw + 1):
        total = 0.0
        squared = 0.0
        covariance = 0.0
        for row, x, centered in prepared:
            candidate_value = row[candidate + x]
            total += candidate_value
            squared += candidate_value * candidate_value
            covariance += centered * candidate_value
        background_variance = squared - total * total / count
        score = (
            covariance / math.sqrt(variance * background_variance)
            if background_variance > 0
            else 0.0
        )
        if score > best_score:
            best_score = score
            best_x = candidate
    return best_x


def _column_means(band: Image.Image) -> list[float]:
    """把行带压成一列（每列均值），即源 ``geetest.ts:251-264`` 的 ``avgBright[x]``。

    ``BOX`` 缩放就是面积平均，等价于源逐行累加再除以行数；差别只有整数舍入
    （实测 ≤0.5），argmin/argmax 不受影响，但比 Python 里逐列求和快两个数量级。

    源只累加 ``x∈[2, W-3]``，第 0/1/W-2/W-1 列在源里恒为 0；这里 BOX 会把它们算成
    真实均值。搜索区间是 ``[PIECE_W, W-30)`` 且 ``PIECE_W ≥ 10``，够不到这几列，
    所以极值位置与源一致。
    """
    column = band.convert("L").resize((band.width, 1), Image.Resampling.BOX)
    return [float(value) for value in _pixels(column)]


def find_geetest_notch(
    crop: Image.Image,
    piece_half_w: float,
    *,
    min_gap: int = 10,
) -> int | None:
    """截图兜底：按列亮度找缺口，返回**图像空间**的拖拽起点，找不到给 ``None``。

    对应 ``geetest.ts:241-309``。源的完整公式是

    ``gapX = svgBox.x + notchCenterX - sliderBox.x - pieceHalfW``

    其中 ``svgBox``/``sliderBox`` 是页面坐标，那是调用方的事；本函数只算前半段
    ``notchCenterX - pieceHalfW``（"拼图块中心与缺口中心对齐时要往右挪多少图像
    像素"），所以 ``crop`` 必须是**挑战图本身**的截图，不含页面上的其它元素。

    * ``W/H`` 直接取 ``crop.size``，调用方应传 ``scale="css"`` 的截图（或先按 CSS
      尺寸 resize），否则 DPR=2 时列位置会全部翻倍——源的 ``geetest.ts:221`` 没有
      ``scale``，按 ``round(box.width)`` 的行宽去索引 2 倍缓冲，正是本文件最需要
      修掉的地方。
    * 左侧 ``round(piece_half_w*2 + 10)`` 列不参与搜索（源 ``:244``）：拼图块从最
      左边开始，它自己的暗色轮廓会盖过缺口。
    * 纵向只统计 15%–85% 的行带（源 ``:245-246``），避开上下装饰边。
    * 优先用最暗列、退化才用最强列边缘（源 ``:294-299`` 的 ``darkX || edgeX``）。
      搜索区间从 ``PIECE_W``(≥10) 开始，所以 ``notch == 0`` 实际不可达，保留这个
      判断只为和源的分支一一对应。

    返回取整到像素：源返回的是浮点（``pieceHalfW`` 可能是 ``x.5``），调用方随后
    还要乘轨道比例，<1px 的差别会被后续几何重读吃掉。
    """
    width, height = crop.size
    # 用 floor(x+0.5) 对齐 JS ``Math.round``：Python 的 ``round`` 是银行家舍入，
    # 半像素时会比源少 1px（同 ``shumei_image._round_half_up``）。
    piece_w = math.floor(piece_half_w * 2 + 10 + 0.5)
    y_start = math.floor(height * _NOTCH_BAND_TOP)
    y_end = math.floor(height * _NOTCH_BAND_BOTTOM)
    if y_end <= y_start or width - _NOTCH_SIDE_MARGIN <= piece_w:
        # 源在空区间下 darkX 停在初值 0 → 走 fallback(120)；这里交回调用方决定。
        return None

    band = crop.crop((0, y_start, width, y_end))
    means = _column_means(band)

    dark_x = 0
    min_bright = math.inf
    for x in range(piece_w, width - _NOTCH_SIDE_MARGIN):
        if means[x] < min_bright:
            min_bright = means[x]
            dark_x = x

    # 源逐像素累加 |b(x-2) - b(x+2)|（``:251-262``）。``ImageChops.offset`` 是环绕
    # 位移，边界两列与源（只扫 x∈[2,W-3]）不同；搜索区间远离边界，argmax 不受影响。
    shifted_left = ImageChops.offset(band, -2, 0)
    shifted_right = ImageChops.offset(band, 2, 0)
    edges = _column_means(ImageChops.difference(shifted_left, shifted_right))

    edge_x = 0
    max_edge = 0.0
    for x in range(piece_w, width - _NOTCH_SIDE_MARGIN):
        if edges[x] > max_edge:
            max_edge = edges[x]
            edge_x = x

    notch = dark_x or edge_x
    if notch == 0:
        return None
    return max(min_gap, math.floor(notch - piece_half_w + 0.5))
