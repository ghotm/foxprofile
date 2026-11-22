"""GeeTest 两个图像算法的离线测试。

金标来自 ``trawl/packages/tiers/tests/geetest.test.ts``：同一套 LCG 合成图，主路径
（纹理 NCC）必须给出 **93**（160×60 / 30×30 / top=15）；真机尺寸 340×212 / 62×62
必须给出 **197**（测绘时用纯 Pillow 复刻实测过）。缺口兜底没有现成夹具，这里用
"暗列 + 强边界"的合成图验证列选择与左侧跳过区域。

除了数值，这里还钉住三件事：

* 背景整体暗化不改变匹配（NCC 对增益不敏感）；
* 退化输入（纯色/透明块、越界、超大图）返回 ``None`` 而不是抛异常；
* 单次识别 < 500ms —— 防止有人把向量化的内层循环改回逐像素 ``load()``。
"""

from __future__ import annotations

import time
from collections.abc import Callable

from PIL import Image

from src.services.challenge.solvers.geetest_image import find_geetest_notch, match_geetest_piece


def _lcg_images(width: int, height: int, pw: int, ph: int, top: int, target: int, seed: int = 37):
    """复刻 ``geetest.test.ts:4-29`` 的夹具：LCG 噪声背景 + 从 ``target`` 处切下的块。

    切走之后把背景里那块乘 0.6 —— 源用"暗化叠色"模拟缺口，正是 NCC 需要免疫的东西。
    """
    pixels = bytearray(width * height * 4)
    state = seed
    for i in range(0, len(pixels), 4):
        state = (state * 1664525 + 1013904223) & 0xFFFFFFFF
        pixels[i] = state & 255
        pixels[i + 1] = (state >> 8) & 255
        pixels[i + 2] = (state >> 16) & 255
        pixels[i + 3] = 255
    tile = bytearray(pw * ph * 4)
    for y in range(4, ph - 4):
        for x in range(4, pw - 4):
            source = ((top + y) * width + target + x) * 4
            destination = (y * pw + x) * 4
            tile[destination : destination + 4] = pixels[source : source + 4]
            for channel in range(3):
                pixels[source + channel] = round(pixels[source + channel] * 0.6)
    return (
        Image.frombytes("RGBA", (width, height), bytes(pixels)),
        Image.frombytes("RGBA", (pw, ph), bytes(tile)),
    )


def _synthetic() -> tuple[Image.Image, Image.Image]:
    """``geetest.test.ts:4-29`` 的原尺寸夹具（期望 93）。"""
    return _lcg_images(160, 60, 30, 30, top=15, target=93)


def _realistic() -> tuple[Image.Image, Image.Image]:
    """v4 真机尺寸（测绘时用 Pillow 原型实测返回 197）。

    注意金标强度：93 直接来自 ``geetest.test.ts``，197 只是原型实测值——若原型与
    本实现共享同一处对源的误读，这条测试发现不了。
    """
    return _lcg_images(340, 212, 62, 62, top=74, target=197, seed=99)


def _scale_rgb(image: Image.Image, factor: float) -> Image.Image:
    """只缩放 RGB 三个通道，保留 alpha。``point`` 会对所有 band 生效，不能直接用。"""

    def scale(value: int) -> int:
        return round(value * factor)

    red, green, blue, alpha = image.split()
    return Image.merge("RGBA", (red.point(scale), green.point(scale), blue.point(scale), alpha))


def _timed(call: Callable[[], object]) -> tuple[object, float]:
    started = time.perf_counter()
    result = call()
    return result, (time.perf_counter() - started) * 1000


def test_matches_darkened_cutout_in_lcg_fixture() -> None:
    background, piece = _synthetic()
    assert match_geetest_piece(background, piece, 15) == 93


def test_matches_realistic_v4_geometry_within_budget() -> None:
    background, piece = _realistic()
    result, elapsed_ms = _timed(lambda: match_geetest_piece(background, piece, 74))
    assert result == 197
    # 实测 ~30ms；500ms 是"别退化成慢算法"的红线，不是性能目标。
    assert elapsed_ms < 500, f"match 用了 {elapsed_ms:.1f}ms"


def test_darkening_the_whole_background_keeps_the_match() -> None:
    """NCC 的分子分母同乘增益，整体变暗不改变 argmax（``geetest.test.ts:26`` 的意图）。"""
    background, piece = _synthetic()
    assert match_geetest_piece(_scale_rgb(background, 0.6), piece, 15) == 93
    assert match_geetest_piece(_scale_rgb(background, 0.6), _scale_rgb(piece, 0.6), 15) == 93


def test_flat_or_transparent_piece_has_no_match() -> None:
    background, piece = _synthetic()
    flat = Image.new("RGBA", piece.size, (255, 255, 255, 255))
    assert match_geetest_piece(background, flat, 15) is None
    transparent = Image.new("RGBA", piece.size, (0, 0, 0, 0))
    assert match_geetest_piece(background, transparent, 15) is None


def test_rejects_out_of_bounds_layouts() -> None:
    background, piece = _synthetic()
    assert match_geetest_piece(background, piece, -1) is None
    assert match_geetest_piece(background, piece, background.height) is None
    assert match_geetest_piece(background, piece, background.height - piece.height + 1) is None
    # 拼图块比背景还宽：源的 pw >= w 守卫。
    assert match_geetest_piece(background, piece.resize((160, 30)), 15) is None
    # 小于 5px 的块没有足够样本。
    assert match_geetest_piece(background, piece.resize((4, 30)), 15) is None
    # 空图（源里对应 "pixels.length 不足"）。
    assert match_geetest_piece(Image.new("RGBA", (0, 0)), piece, 0) is None


def test_rejects_oversized_images() -> None:
    # 背景 1001×1000 = 1,001,000 > 1e6。
    huge_background = Image.new("RGBA", (1001, 1000), (10, 10, 10, 255))
    _, piece = _synthetic()
    assert match_geetest_piece(huge_background, piece, 0) is None
    # 拼图块 400×300 = 120,000 > 1e5（背景足够宽，先命中面积守卫）。
    big_piece = Image.new("RGBA", (400, 300), (10, 10, 10, 255))
    wide_background = Image.new("RGBA", (600, 400), (200, 200, 200, 255))
    assert match_geetest_piece(wide_background, big_piece, 0) is None


def test_accepts_rgb_background_and_flattens_the_piece_alpha() -> None:
    """背景可以是 RGB（alpha 视为全不透明）。拼图块则**必须**带 alpha：RGB 化会把
    透明边框变成不透明的黑色，3×3 腐蚀再也排不掉它们，纹理匹配随之消失——源的
    ``RgbaImage`` 同样要求四通道。这条测试保证两种情况都不抛异常、行为可预期。
    """
    background, piece = _synthetic()
    assert match_geetest_piece(background.convert("RGB"), piece, 15) == 93
    assert match_geetest_piece(background, piece.convert("RGB"), 15) is None


def _notch_crop() -> Image.Image:
    """340×212 的"暗缺口 + 强边界"合成图。

    缺口阴影在 x=200..211（亮度 40）；x=0..7 还有一条**更黑**的干扰列（亮度 0），
    它落在源的"跳过拼图块"区域里，必须被忽略。x=150 的白线原本是想验证"最暗列
    优先于最强边缘"，但源的边缘分支实际不可达（``min_bright`` 初值 inf、搜索区间
    从 ``PIECE_W``(≥10) 开始，``dark_x`` 恒胜），所以这条白线现在只起"强边缘不得
    干扰选列"的保险作用。
    """
    image = Image.new("L", (340, 212), 210)
    pixels = image.load()
    for y in range(212):
        for x in range(0, 8):
            pixels[x, y] = 0
        for x in range(200, 212):
            pixels[x, y] = 40
        pixels[150, y] = 255
    return image


def test_notch_picks_darkest_column_outside_the_piece_area() -> None:
    # PIECE_W = round(31*2 + 10) = 72：x=0 那条更黑的列被跳过，缺口 200 胜出。
    assert find_geetest_notch(_notch_crop(), 31) == 200 - 31


def test_notch_uses_the_same_piece_offset_as_the_source_formula() -> None:
    assert find_geetest_notch(_notch_crop(), 60) == 200 - 60
    # PIECE_W = round(95*2 + 10) = 200，缺口第一列刚好落在搜索区间起点。
    assert find_geetest_notch(_notch_crop(), 95) == 200 - 95


def test_notch_honours_min_gap() -> None:
    # 源 ``geetest.ts:309`` 的 ``max(10, gapX)``；正常几何下 gapX 远大于 10，这里用
    # 自定义下限证明参数确实生效（调用方可以要求一个更大的最小拖动量）。
    assert find_geetest_notch(_notch_crop(), 31, min_gap=500) == 500


def test_notch_returns_none_when_the_search_range_is_empty() -> None:
    # 宽度 60、half=27 → PIECE_W=64 > 60-30，区间为空；源此时 darkX 停在 0 走 fallback。
    assert find_geetest_notch(Image.new("L", (60, 50), 200), 27) is None
    # 高度 1 → 15%–85% 的行带取不出任何一行。
    assert find_geetest_notch(Image.new("L", (100, 1), 200), 5) is None


def test_notch_accepts_rgb_crop_and_is_fast() -> None:
    crop = _notch_crop().convert("RGB")
    result, elapsed_ms = _timed(lambda: find_geetest_notch(crop, 31))
    assert result == 200 - 31
    assert elapsed_ms < 500, f"notch 用了 {elapsed_ms:.1f}ms"
