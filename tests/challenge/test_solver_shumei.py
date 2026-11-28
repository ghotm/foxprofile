"""数美 ``spatial_select`` 点选求解器的离线测试（fake page，不启浏览器、不联网）。

金标来源：``trawl/packages/tiers/src/solvers/shumei.ts``

* ``:8-37`` widget 状态探针（恰好 1 个 root、``mode-spatial_select``、成功态、题图指纹）；
* ``:39-63`` 发现窗口（多 root / 其它题型 → 立刻放弃；有 SDK 初始化迹象才等）；
* ``:78-96`` 等 ``loaded``、滚动、重读状态、尺寸守卫；
* ``:98-107`` 元素截图 + PNG 长度/像素上限；
* ``:108-118`` 分析 → 点 bbox 中心（按 CSS/解码尺寸换算）；
* ``:120-129`` 结果窗口（``verified`` 才算成功，关弹窗不算）；
* ``:114``/``:127`` 点击前/结果里 ``src`` 变了 → 重新取图。

fake page 按脚本里的 ``/* foxprofile:challenge:shumei-* */`` 标记分派，并记录每一次
页面调用。题图是 300×150 的合成场景（小 24×24 红 + 大 50×50 红 + 绿），任务 1 实测
最小红块 bbox 中心 = ``(71.5, 41.5)``。
"""

from __future__ import annotations

import asyncio
import io
from typing import Any

import pytest
from PIL import Image

from src.services.challenge.budget import Budget
from src.services.challenge.solvers import shumei as shumei_solver
from src.services.challenge.solvers.shumei_image import analyze_click_captcha

_W, _H = 300, 150
_PROMPT = "点击图中最小的红色物体"
_ID = "sm-root-1"
_TARGET = {"x": 71.5, "y": 41.5}
_RED = (220, 30, 40)
_IMAGE_SELECTOR = ".shumei_captcha_wrapper .shumei_captcha_loaded_img_bg"


def run(coro: Any) -> Any:
    return asyncio.run(coro)


# ---------------------------------------------------------------- 图像夹具


def _scene(width: int = _W, height: int = _H) -> Image.Image:
    """数美风格的题图：浅灰噪点底 + 小 24×24 红 + 大 50×50 红 + 20×20 绿。"""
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


def _asymmetric_scene(
    *,
    left: int = 60,
    top: int = 30,
    arm: int = 12,
    size: int = 40,
) -> Image.Image:
    """L 形红色块：bbox 中心 ``(79.5, 49.5)``，质心 ``(73.74, 55.26)``。

    竖臂 ``arm×size`` + 横脚 ``size×arm``（缺右上角）。实心矩形会让 ``bx==cx``、
    ``by==cy``，改点质心也测不出来；这个夹具让两个方向都明显分开（>1px）。
    """
    image = Image.new("RGB", (_W, _H), (245, 245, 240))
    pixels = image.load()
    for y in range(_H):
        for x in range(_W):
            noise = (x * 7 + y * 13) % 12
            pixels[x, y] = (200 + noise, 205 + noise, 210 + noise)
    for y in range(top, top + size):
        for x in range(left, left + arm):
            pixels[x, y] = _RED
    for y in range(top + size - arm, top + size):
        for x in range(left, left + size):
            pixels[x, y] = _RED
    return image.convert("RGBA")


def _red_geometry(image: Image.Image) -> tuple[float, float, float, float]:
    """独立于求解器扫描红色像素，返回 ``(bbox 中心 x, y, 质心 x, y)``。"""
    pixels = image.load()
    xs: list[int] = []
    ys: list[int] = []
    for y in range(image.height):
        for x in range(image.width):
            if pixels[x, y][:3] == _RED:
                xs.append(x)
                ys.append(y)
    assert xs, "夹具里没有红色像素"
    return (
        (min(xs) + max(xs)) / 2,
        (min(ys) + max(ys)) / 2,
        sum(xs) / len(xs),
        sum(ys) / len(ys),
    )


def _png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


# ---------------------------------------------------------------- fake page


class _Widget:
    """可变的 widget 状态；点击/截图钩子直接改这些字段来模拟 SDK。"""

    def __init__(
        self,
        *,
        ident: str = _ID,
        visible: bool = True,
        verified: bool = False,
        loaded: bool = True,
        src: str = "puzzle-1",
        prompt: str = _PROMPT,
        width: float = float(_W),
        height: float = float(_H),
        x: float = 0.0,
        y: float = 0.0,
    ) -> None:
        self.id = ident
        self.visible = visible
        self.verified = verified
        self.loaded = loaded
        self.src = src
        self.prompt = prompt
        self.width = width
        self.height = height
        self.x = x
        self.y = y

    def payload(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "visible": self.visible,
            "verified": self.verified,
            "loaded": self.loaded,
            "src": self.src,
            "prompt": self.prompt,
            "width": self.width,
            "height": self.height,
            "x": self.x,
            "y": self.y,
        }


class _FakeLocator:
    def __init__(self, page: _FakePage) -> None:
        self._page = page

    @property
    def first(self) -> _FakeLocator:
        return self

    async def scroll_into_view_if_needed(self, **kwargs: Any) -> None:
        self._page.scrolls.append(kwargs)

    async def screenshot(self, **kwargs: Any) -> bytes:
        self._page.screenshots.append(kwargs)
        if self._page.on_screenshot is not None:
            self._page.on_screenshot(self._page)
        return self._page.png_bytes

    async def click(self, **kwargs: Any) -> None:
        self._page.clicks.append(kwargs)
        if self._page.on_click is not None:
            self._page.on_click(self._page)


class _FakePage:
    """只实现求解器声明的那两个能力；其它属性访问直接失败。"""

    def __init__(
        self,
        widget: _Widget | None = None,
        *,
        initializing: bool = False,
        png_bytes: bytes | None = None,
    ) -> None:
        self.widget = widget
        self.initializing = initializing
        self.png_bytes = _png(_scene()) if png_bytes is None else png_bytes
        self.on_click: Any = None
        self.on_screenshot: Any = None
        self.evaluations: list[tuple[str, object]] = []
        self.locator_calls: list[str] = []
        self.scrolls: list[dict[str, Any]] = []
        self.screenshots: list[dict[str, Any]] = []
        self.clicks: list[dict[str, Any]] = []

    @property
    def click_positions(self) -> list[dict[str, float]]:
        return [call["position"] for call in self.clicks]

    async def evaluate(self, expression: str, arg: object = None) -> object:
        self.evaluations.append((expression, arg))
        if "shumei-state" in expression:
            assert isinstance(arg, dict) and arg.get("widget") and arg.get("image")
            return None if self.widget is None else self.widget.payload()
        if "shumei-initializing" in expression:
            assert isinstance(arg, str) and arg
            return self.initializing
        raise AssertionError(f"未预期的 evaluate 脚本: {expression!r}")

    def locator(self, selector: str) -> _FakeLocator:
        assert selector == _IMAGE_SELECTOR, f"选择器与源不一致: {selector!r}"
        self.locator_calls.append(selector)
        return _FakeLocator(self)

    def __getattr__(self, name: str) -> object:
        if name.startswith("__"):
            raise AttributeError(name)
        raise AssertionError(f"求解器不应访问 page.{name}")


def _page(**kwargs: Any) -> _FakePage:
    """一页默认就绪的数美 spatial_select：图可分析，点对就通过。"""
    page = _FakePage(_Widget(), **kwargs)
    page.on_click = lambda target: setattr(target.widget, "verified", True)
    return page


# ---------------------------------------------------------------- 发现


def test_single_spatial_select_root_is_discovered() -> None:
    """``shumei.ts:12-18``：恰好 1 个 root 且 ``mode-spatial_select`` 才算发现。"""
    page = _FakePage(_Widget())
    assert run(shumei_solver.has_shumei_widget(page, Budget(1_000))) is True
    # 只读了状态，没有碰元素。
    assert page.locator_calls == []


@pytest.mark.parametrize("reason", ["multiple-roots", "mode-select", "mode-icon_select"])
def test_unsupported_widget_is_captcha_required_without_clicking(reason: str) -> None:
    """``shumei.ts:15-16,48-50``：多 root / 其它题型 → 放弃，绝不点。

    fake 复刻 JS 探针的返回值：状态探针给 ``undefined``，初始化探针给 ``false``
    （源在 JS 里就把这两种情况挡掉了，见下一条用例对脚本原文的断言）。
    """
    page = _FakePage(widget=None, initializing=False)
    budget = Budget(2_000)
    assert run(shumei_solver.solve_shumei(page, budget, poll_ms=1)) == "captcha-required"
    assert page.clicks == [] and page.screenshots == [] and page.locator_calls == []
    assert budget.remaining() > 1_000


def test_probes_stay_in_the_isolated_world() -> None:
    """两个探针只读 DOM，不需要页面 JS 对象，因此都不该带 ``mw:`` 前缀。"""
    page = _FakePage(widget=None, initializing=False)
    assert run(shumei_solver.has_shumei_widget(page, Budget(1_000))) is False
    assert page.evaluations
    assert all(not text.startswith("mw:") for text, _ in page.evaluations)


def test_widget_probe_js_keeps_the_source_predicates() -> None:
    """``shumei.ts:12-18,46-56``：状态/初始化两个探针的关键判据逐字照抄。"""
    page = _FakePage(widget=None, initializing=False)
    assert run(shumei_solver.has_shumei_widget(page, Budget(1_000))) is False
    state_js = next(text for text, _ in page.evaluations if "shumei-state" in text)
    init_js = next(text for text, _ in page.evaluations if "shumei-initializing" in text)

    # 状态探针：排除模板、恰好 1 个 root、只接 spatial_select、成功态在同一 root 内。
    assert 'closest("template,noscript")' in state_js
    assert "roots.length !== 1" in state_js
    assert "mode-spatial_select" in state_js
    assert ".shumei_captcha_slide_wrapper.select_success" in state_js
    assert "currentSrc ||" in state_js and ".shumei_captcha_slide_tips" in state_js

    # 初始化探针：多 root 或其它 mode 直接判否；只对 smcp 脚本/initSMCaptcha 继续等。
    assert "roots.length > 1" in init_js
    assert "mode-(?:slide|auto_slide|select|icon_select|seq_select)" in init_js
    assert r"\/smcp(?:\.min)?\.js" in init_js
    assert r"\binitSMCaptcha\s*\(" in init_js


def test_already_verified_is_ok_without_touching_the_page() -> None:
    """``shumei.ts:76``：首轮就是成功态 → 直接 ``ok``。"""
    page = _FakePage(_Widget(verified=True))
    assert run(shumei_solver.solve_shumei(page, Budget(1_000))) == "ok"
    assert page.screenshots == [] and page.clicks == [] and page.scrolls == []


# ---------------------------------------------------------------- 点击


def test_analyze_separates_the_bbox_centre_from_the_centroid() -> None:
    """``shumeiImage.ts:210-215``：``bx/by`` 是 bbox 中心，``cx/cy`` 是质心。"""
    image = _asymmetric_scene()
    bx, by, cx, cy = _red_geometry(image)
    target = analyze_click_captcha(image, _PROMPT)
    assert target is not None
    assert target.bx == pytest.approx(bx)
    assert target.by == pytest.approx(by)
    assert target.cx == pytest.approx(cx)
    assert target.cy == pytest.approx(cy)
    # 夹具本身必须让两种"中心"分开，否则下面的点击测试没有区分力。
    assert abs(target.bx - target.cx) > 1
    assert abs(target.by - target.cy) > 1


def test_clicks_the_bbox_centre_not_the_centroid_on_an_asymmetric_blob() -> None:
    """``shumei.ts:117``：畸形色块点击的是 bbox 中心，不是质心。"""
    target = analyze_click_captcha(_asymmetric_scene(), _PROMPT)
    assert target is not None
    page = _page(png_bytes=_png(_asymmetric_scene()))
    assert run(shumei_solver.solve_shumei(page, Budget(3_000), poll_ms=1)) == "ok"
    position = page.click_positions[0]
    assert position["x"] == pytest.approx(target.bx)
    assert position["y"] == pytest.approx(target.by)
    # 明确排除质心：两者相差 >1px，改点 ``cx/cy`` 会落在这里。
    assert abs(position["x"] - target.cx) > 1
    assert abs(position["y"] - target.cy) > 1


def test_click_position_uses_the_box_read_after_the_screenshot() -> None:
    """``:117``：截图后元素尺寸变了，换算分母仍是分析过的 ``fitted`` 尺寸。"""
    target = analyze_click_captcha(_asymmetric_scene(), _PROMPT)
    assert target is not None
    page = _page(png_bytes=_png(_asymmetric_scene()))

    def shrink_after_screenshot(shot: _FakePage) -> None:
        # 截图按 300×150 分析；点击前读到的却是缩小一半的盒子。
        shot.widget.width, shot.widget.height = float(_W // 2), float(_H // 2)

    page.on_screenshot = shrink_after_screenshot
    assert run(shumei_solver.solve_shumei(page, Budget(3_000), poll_ms=1)) == "ok"
    position = page.click_positions[0]
    assert position["x"] == pytest.approx(target.bx * 0.5)
    assert position["y"] == pytest.approx(target.by * 0.5)
    assert abs(position["x"] - target.cx * 0.5) > 0.5


def test_widget_id_change_after_the_screenshot_aborts_without_clicking() -> None:
    """``:114``：点前 widget 被重建（``id`` 变了）→ 放弃，不点旧坐标。"""
    page = _page()

    def swap_id(shot: _FakePage) -> None:
        shot.widget.id = "sm-root-2"

    page.on_screenshot = swap_id
    assert run(shumei_solver.solve_shumei(page, Budget(3_000), poll_ms=1)) == "captcha-required"
    assert len(page.screenshots) == 1
    assert page.clicks == []


def test_clicks_the_bbox_center_of_the_smallest_blob() -> None:
    """``shumeiImage.ts:210-215`` + ``shumei.ts:117``：最小红块的 bbox 中心。"""
    page = _page()
    assert run(shumei_solver.solve_shumei(page, Budget(3_000), poll_ms=1)) == "ok"
    assert page.locator_calls == [_IMAGE_SELECTOR]
    assert len(page.scrolls) == 1
    assert page.screenshots[0]["scale"] == "css"
    # 当前尺寸与解码尺寸都是 300×150 → 比值 1。
    assert page.click_positions == [{"x": _TARGET["x"], "y": _TARGET["y"]}]


def test_screenshot_is_resized_back_to_the_css_box_when_dpr_scales_it() -> None:
    """``:117`` 的比值是 DPR 兜底：2× 截图先归一到 CSS 尺寸再换算。"""
    page = _page(png_bytes=_png(_scene().resize((_W * 2, _H * 2), Image.Resampling.NEAREST)))
    assert run(shumei_solver.solve_shumei(page, Budget(3_000), poll_ms=1)) == "ok"
    assert page.click_positions == [{"x": _TARGET["x"], "y": _TARGET["y"]}]


def test_src_change_before_the_click_refetches_instead_of_clicking() -> None:
    """``:114``：分析期间换图 → ``continue``，绝不点旧坐标。"""
    page = _page()
    shots = {"n": 0}

    def swap_on_first_screenshot(target: _FakePage) -> None:
        shots["n"] += 1
        if shots["n"] == 1:
            target.widget.src = "puzzle-2"

    page.on_screenshot = swap_on_first_screenshot
    assert run(shumei_solver.solve_shumei(page, Budget(3_000), poll_ms=1)) == "ok"
    assert shots["n"] == 2  # 第一轮发现换图 → 第二轮重新取图
    assert page.click_positions == [{"x": _TARGET["x"], "y": _TARGET["y"]}]


def test_click_position_follows_the_current_css_box() -> None:
    """``:117``：截图按 CSS 盒子归一后再分析，点击坐标落在缩小后的元素上。"""
    page = _page()
    page.widget.width, page.widget.height = float(_W // 2), float(_H // 2)
    assert run(shumei_solver.solve_shumei(page, Budget(3_000), poll_ms=1)) == "ok"
    # 截图是 300×150，被 resize 到 CSS 盒子 150×75 后，小 24×24 块落在 30..41
    # → bbox 中心 35.5（与原始 71.5 的比例一致，像素取整带来 0.5 偏差）。
    assert page.click_positions == [{"x": 35.5, "y": 20.5}]


# ---------------------------------------------------------------- 结果窗口


def test_closed_popup_is_not_success() -> None:
    """``:126``：弹窗关掉 ≠ 通过（真实 SDK 拒绝后就是隐藏）。"""
    page = _page()
    page.on_click = lambda target: setattr(target.widget, "visible", False)
    assert run(shumei_solver.solve_shumei(page, Budget(3_000), poll_ms=1)) == "captcha-required"
    assert len(page.clicks) == 1  # 关掉之后不再重试


def test_verified_but_hidden_popup_is_not_success() -> None:
    """``:125-126``：SDK 先置成功态再瞬间隐藏 → 仍不算通过。

    这是真机高发态：任务 4 联调若证伪需反向放宽并同步改测试。
    """
    page = _page()

    def verify_then_hide(target: _FakePage) -> None:
        target.widget.verified = True
        target.widget.visible = False

    page.on_click = verify_then_hide
    assert run(shumei_solver.solve_shumei(page, Budget(3_000), poll_ms=1)) == "captcha-required"
    assert len(page.clicks) == 1  # 隐藏之后不再重试


def test_rejected_round_with_a_new_image_retries_and_succeeds() -> None:
    """``:127``：结果窗口里 ``src`` 变了 → 下一轮；第二轮点对 → ``ok``。"""
    page = _page()

    def reject_then_accept(target: _FakePage) -> None:
        if len(target.clicks) == 1:
            target.widget.src = "puzzle-2"
            target.widget.verified = False
        else:
            target.widget.verified = True

    page.on_click = reject_then_accept
    assert run(shumei_solver.solve_shumei(page, Budget(4_000), poll_ms=1)) == "ok"
    assert len(page.screenshots) == 2
    assert page.click_positions == [
        {"x": _TARGET["x"], "y": _TARGET["y"]},
        {"x": _TARGET["x"], "y": _TARGET["y"]},
    ]


def test_exhausted_attempts_are_captcha_required() -> None:
    """``:78``：3 轮都被拒（每次都换图）→ 交回人工。"""
    page = _page()

    def always_reject(target: _FakePage) -> None:
        target.widget.src = f"puzzle-{len(target.clicks) + 1}"
        target.widget.verified = False

    page.on_click = always_reject
    assert run(shumei_solver.solve_shumei(page, Budget(4_000), poll_ms=1)) == "captcha-required"
    assert len(page.clicks) == 3


def test_exhausted_budget_is_timeout() -> None:
    """预算耗尽 → ``timeout``（结果窗口被 ``min(4000, remaining)`` 截断）。

    这里**不**断言点击次数：150ms 的预算在负载高的机器上可能在首次点击前就耗尽，
    那样 ``clicks`` 为 0、结论仍是 ``timeout``——那是正确行为，不是缺陷。
    "点一次后走到结果窗口结束"另见下面那条预算更宽的用例。
    """
    page = _page()
    page.on_click = lambda target: None  # 永不 verified/换图/隐藏
    budget = Budget(150)
    assert run(shumei_solver.solve_shumei(page, budget, poll_ms=1)) == "timeout"
    assert len(page.clicks) <= 1
    assert budget.remaining() == 0


def test_one_click_then_the_result_window_runs_to_the_deadline() -> None:
    """点一次之后，结果窗口一直观察到预算用完，只会有那一次点击。

    预算给得足够宽（1s），保证首次点击一定发生在预算耗尽之前；点击后
    ``_await_result`` 的窗口是 ``min(4000, remaining)``，会把剩下的时间全部用掉，
    所以不会出现第二次点击。
    """
    page = _page()
    page.on_click = lambda target: None
    budget = Budget(1_000)
    assert run(shumei_solver.solve_shumei(page, budget, poll_ms=1)) == "timeout"
    assert len(page.clicks) == 1
    assert budget.remaining() == 0


# ---------------------------------------------------------------- 拒绝路径


@pytest.mark.parametrize(
    ("width", "height", "max_pixels"),
    [
        (1200.0, 600.0, 262_144),  # 宽超 1024 且面积超限
        (800.0, 400.0, 262_144),  # 宽高都合法，但 320,000 > 262,144
        (100.0, 100.0, 5_000),  # 调用方收紧的 max_pixels
    ],
)
def test_oversized_widget_is_captcha_required(width: float, height: float, max_pixels: int) -> None:
    """``:89-96``：尺寸守卫在读图之前，超限直接放弃。"""
    page = _page()
    page.widget.width, page.widget.height = width, height
    assert (
        run(shumei_solver.solve_shumei(page, Budget(2_000), poll_ms=1, max_pixels=max_pixels))
        == "captcha-required"
    )
    assert page.screenshots == [] and page.clicks == []


def test_screenshot_over_the_pixel_cap_is_rejected_before_decoding() -> None:
    """``:104-107``：PNG 的 IHDR 尺寸超上限 → 不解码、不分析（防解压炸弹）。"""
    page = _page(png_bytes=_png(Image.new("RGB", (600, 600), (250, 250, 250))))
    assert run(shumei_solver.solve_shumei(page, Budget(2_000), poll_ms=1)) == "captcha-required"
    assert page.screenshots != [] and page.clicks == []


@pytest.mark.parametrize(
    "prompt",
    [
        "点击图中最大的红色物体",  # 不是"最小"
        "点击蓝色物体",  # 没有"最小"
        "点击红色和蓝色中最小的物体",  # 两个颜色组 → 不猜
        "点击图中最小的物体",  # 没有颜色词
    ],
)
def test_unusable_prompt_is_captcha_required(prompt: str) -> None:
    """``shumeiImage.ts:171-172``：只支持"最小 + 单一颜色"。"""
    page = _page()
    page.widget.prompt = prompt
    assert run(shumei_solver.solve_shumei(page, Budget(2_000), poll_ms=1)) == "captcha-required"
    assert len(page.screenshots) == 1 and page.clicks == []


def test_page_errors_only_log_and_never_escape() -> None:
    """``shumei.ts:131-134``：页面异常只记日志，返回值仍是 ``Resolution``。"""

    class _Broken:
        async def evaluate(self, expression: str, arg: object = None) -> object:
            raise RuntimeError("Execution context was destroyed")

        def locator(self, selector: str) -> object:
            raise RuntimeError("frame detached")

    assert run(shumei_solver.solve_shumei(_Broken(), Budget(1_000))) in (
        "captcha-required",
        "timeout",
    )
