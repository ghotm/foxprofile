"""数美点选（spatial_select）图像算法的离线测试。

金标来自 ``shumei.test.ts:25-95`` 与 ``shumeiRegression.test.ts:34-53``，外加测绘
时用纯 Pillow 复刻后实测的 300×150 夹具（小 24×24 红 + 大 50×50 红 + 绿 → 目标
bbox 中心 71.5 / 41.5）。

这里钉住四件事：颜色词归并、提示语门禁（只认"最小 + 单一颜色"）、尺寸守卫不抛异常、
以及返回坐标是**解码像素**空间（2× 图必须给出 2× 坐标，由调用方按 DPR 缩回去）。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import FrozenInstanceError

import pytest
from PIL import Image

from src.services.challenge.solvers.shumei_image import (
    MAX_SHUMEI_PIXELS,
    ShumeiTarget,
    analyze_click_captcha,
    detect_target_color,
)

SMALLEST_RED = "点击图中最小的红色物体"


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        ("红色", "红"),
        ("请点击红色物体", "红"),
        ("黄色", "黄"),
        ("橙色", "黄"),
        ("绿色", "绿"),
        ("青色", "绿"),
        ("蓝色", "蓝"),
        ("紫色", "蓝"),
        ("点击图中最小的红色物体", "红"),
        ("click the SMALLEST red thing", None),  # 颜色词只有中文（源同）
    ],
)
def test_detect_target_color(prompt: str, expected: str | None) -> None:
    assert detect_target_color(prompt) == expected


@pytest.mark.parametrize(
    "prompt",
    [
        "点击红色和蓝色物体",  # 两个颜色组 → 不猜
        "点击物体",  # 一个颜色词都没有
        "",
    ],
)
def test_detect_target_color_rejects_ambiguous_prompts(prompt: str) -> None:
    assert detect_target_color(prompt) is None


def _red_square(size: int = 8, side: int = 10) -> Image.Image:
    """``size×size`` 的红块居中放在 ``side×side`` 的透明画布上（源 ``shumei.test.ts:54-67``）。"""
    image = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    pixels = image.load()
    start = (side - size) // 2
    for y in range(start, start + size):
        for x in range(start, start + size):
            pixels[x, y] = (255, 0, 0, 255)
    return image


def _scene(width: int = 300, height: int = 150) -> Image.Image:
    """数美风格的题图：带轻微噪点的浅灰底 + 小 24×24 红 + 大 50×50 红 + 20×20 绿。"""
    image = Image.new("RGB", (width, height), (245, 245, 240))
    pixels = image.load()
    for y in range(height):
        for x in range(width):
            noise = (x * 7 + y * 13) % 12
            pixels[x, y] = (200 + noise, 205 + noise, 210 + noise)
    for left, top, size, color in (
        (60, 30, 24, (220, 30, 40)),
        (180, 60, 50, (210, 25, 35)),
        (250, 20, 20, (40, 190, 60)),
    ):
        for y in range(top, top + size):
            for x in range(left, left + size):
                pixels[x, y] = color
    return image.convert("RGBA")


def _timed(call: Callable[[], object]) -> tuple[object, float]:
    started = time.perf_counter()
    result = call()
    return result, (time.perf_counter() - started) * 1000


def test_finds_small_red_blob_in_synthetic_puzzle() -> None:
    target = analyze_click_captcha(_scene(), SMALLEST_RED)
    assert target is not None
    assert target.color == "红"
    # 面积升序取第一个：24×24 的小块，不是 50×50 的大块。
    assert target.area == 24 * 24
    assert (target.bx, target.by) == (71.5, 41.5)
    # bbox 中心 == 质心（实心矩形）。
    assert (target.cx, target.cy) == (71.5, 41.5)


def test_small_blob_wins_over_the_large_one() -> None:
    scene = _scene()
    small = analyze_click_captcha(scene, SMALLEST_RED, min_area=1)
    assert small is not None and small.area == 24 * 24
    # 只要求"紫色"（图里没有紫色）→ 没有候选；同图仍然只挑红块。
    assert analyze_click_captcha(scene, "点击图中最小的紫色物体", min_area=1) is None


def test_morphological_close_merges_a_blob_split_by_a_hairline() -> None:
    """5×5 闭运算填掉 1px 裂缝（源 ``shumeiImage.ts:279``）。

    24×24 红块被一条 1px 背景线拦腰劈开：没有膨胀+腐蚀时是两个 24×11 / 24×12 的
    小块，面积升序会选中上半边、bbox 中心偏到 ``y=25``；闭运算把它们合回一个整块，
    面积恢复 24×24、中心回到 ``(51.5, 31.5)``。删掉形态学这一步，本测试必红。
    """
    image = Image.new("RGBA", (120, 80), (245, 245, 240, 255))
    pixels = image.load()
    for y in range(20, 44):
        for x in range(40, 64):
            pixels[x, y] = (220, 30, 40, 255)
    for x in range(40, 64):
        pixels[x, 31] = (245, 245, 240, 255)  # 1px 裂缝

    target = analyze_click_captcha(image, SMALLEST_RED)
    assert target is not None
    assert target.area == 24 * 24
    assert (target.bx, target.by) == (51.5, 31.5)


def test_finds_small_red_square_like_the_source_test() -> None:
    """``shumei.test.ts:69-74``：10×10 画布里的 8×8 红块，``minArea=10``。"""
    target = analyze_click_captcha(_red_square(), SMALLEST_RED, s_min=0.1, v_min=0.1, min_area=10)
    assert target is not None
    assert target.color == "红"
    assert (target.bx, target.by) == (4.5, 4.5)


def test_missing_color_has_no_target() -> None:
    """``shumei.test.ts:76-94``：红块 + "蓝色"提示 → 没有候选。"""
    assert analyze_click_captcha(_red_square(), "点击图中最小的蓝色物体") is None


@pytest.mark.parametrize(
    "prompt",
    [
        "点击图中最大的红色物体",  # 只支持"最小"
        "点击红色和蓝色物体",  # 两个颜色组
        "点击红色物体",  # 没有"最小"
    ],
)
def test_unsupported_instructions_have_no_target(prompt: str) -> None:
    assert analyze_click_captcha(_red_square(), prompt) is None


def test_empty_alpha_is_not_foreground() -> None:
    """红但不透明的反例：alpha < 128 的像素不进掩码（源 ``:177``）。"""
    image = Image.new("RGBA", (30, 30), (255, 0, 0, 0))
    assert analyze_click_captcha(image, SMALLEST_RED) is None


@pytest.mark.parametrize(
    ("width", "height"),
    [
        (0, 0),
        (1, 1),
        (513, 512),  # 262,656 > 262,144
        (10_000, 10_000),
    ],
)
def test_size_guards_return_none_without_raising(width: int, height: int) -> None:
    if width * height > MAX_SHUMEI_PIXELS:
        # 只为提供尺寸元数据：守卫在读像素之前就返回，模式无关紧要（用 1bit 省内存）。
        image = Image.new("1", (width, height))
    else:
        image = Image.new("RGBA", (width, height), (255, 0, 0, 255))
    assert analyze_click_captcha(image, SMALLEST_RED) is None


def test_max_pixels_boundary_is_inclusive() -> None:
    # 512×512 = 262,144 恰好等于上限，必须放行；默认面积阈值 655，所以红块要够大。
    image = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
    pixels = image.load()
    for y in range(10, 50):
        for x in range(10, 50):
            pixels[x, y] = (255, 0, 0, 255)
    target = analyze_click_captcha(image, SMALLEST_RED)
    assert target is not None and target.color == "红"


def test_default_min_area_matches_js_rounding() -> None:
    """300×150 的默认阈值是 ``Math.round(112.5) == 113``，不是 Python 的 ``round`` → 112。

    112 px 的红块（14×8）刚好被丢掉；把阈值显式降到 10 就能找到 —— 这条测试同时钉住
    了阈值公式和"面积不足就丢"的行为。
    """
    scene = Image.new("RGB", (300, 150), (200, 205, 210))
    pixels = scene.load()
    for y in range(60, 68):
        for x in range(100, 114):
            pixels[x, y] = (230, 20, 30)
    scene = scene.convert("RGBA")
    assert analyze_click_captcha(scene, SMALLEST_RED) is None
    target = analyze_click_captcha(scene, SMALLEST_RED, min_area=10)
    assert target is not None and target.area == 14 * 8


def test_double_scale_returns_decoded_pixel_coordinates() -> None:
    """DPR 回归：2× 图上的目标是 2× 坐标；除以缩放比才回到 CSS 空间（源 ``shumei.ts:117``）。"""
    scene = _scene()
    doubled = scene.resize((scene.width * 2, scene.height * 2), Image.Resampling.NEAREST)
    target = analyze_click_captcha(doubled, SMALLEST_RED)
    assert target is not None
    # NEAREST 2× 会让 bbox 右/下边界多占半像素，因此 71.5→143.5、41.5→83.5；
    # 除以 2 后与单倍结果差 ≤0.5px，这正是调用方按 current/decoded 比值缩放的意义。
    assert target.bx == pytest.approx(143.5)
    assert target.by == pytest.approx(83.5)
    assert target.bx / 2 == pytest.approx(71.5, abs=0.5)
    assert target.by / 2 == pytest.approx(41.5, abs=0.5)


def test_analysis_is_fast_enough_for_a_single_click() -> None:
    scene = _scene()
    target, elapsed_ms = _timed(lambda: analyze_click_captcha(scene, SMALLEST_RED))
    assert isinstance(target, ShumeiTarget)
    # 实测 ~15ms；500ms 是"连通域退化成全图扫描"的红线。
    assert elapsed_ms < 500, f"分析用了 {elapsed_ms:.1f}ms"


def test_target_is_immutable_snapshot() -> None:
    target = analyze_click_captcha(_scene(), SMALLEST_RED)
    assert target is not None
    with pytest.raises(FrozenInstanceError):
        target.area = 1  # type: ignore[misc]
