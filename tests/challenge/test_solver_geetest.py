"""GeeTest 滑块求解器的离线测试（fake page，不启浏览器、不联网）。

金标来源：``trawl/packages/tiers/src/solvers/geetest.ts``

* ``:42-60`` 挂载窗口：先判成功 → 找验证按钮（只点一次）→ 找拼图；
* ``:62-80`` 就绪窗口：三个 box 连续两次采样稳定（每字段 <0.5px）；
* ``:83-98`` 取图 + 重读几何 + 匹配/兜底 + 轨道比例；
* ``:102-112`` 拖动：move(中心) → down → move(起点+距离, steps=1) → up（finally）；
* ``:114-131`` 结果窗口 4s + 刷新重试；
* ``:323-335`` 成功判据（可见的 success 节点）。

fake page 按脚本里的 ``/* foxprofile:challenge:geetest-* */`` 标记分派，并记录每一次
页面调用，因此测试能断言"点了谁、拖到哪、释放了没有"。几何值取 160×60 的背景与
30×30 的拼图块（``geetest.test.ts:4-29`` 的夹具），纹理匹配期望 93。
"""

from __future__ import annotations

import asyncio
import base64
import io
import time
from typing import Any

import pytest
from PIL import Image

from src.services.challenge.budget import Budget
from src.services.challenge.solvers import geetest as geetest_solver

_BG_W, _BG_H = 160, 60
_PIECE_W, _PIECE_H = 30, 30
_TOP = 15
_TARGET = 93  # 纹理匹配在夹具上的期望偏移（geetest.test.ts:33）

# 手柄中心 (15, 90)；拖对之后终点 = 15 + 93 = 108。
_HANDLE_CENTER = (15.0, 90.0)
_DRAG_END = 108.0


def run(coro: Any) -> Any:
    return asyncio.run(coro)


# ---------------------------------------------------------------- 图像夹具


def _lcg_pair(
    width: int = _BG_W,
    height: int = _BG_H,
    pw: int = _PIECE_W,
    ph: int = _PIECE_H,
    top: int = _TOP,
    target: int = _TARGET,
    seed: int = 37,
) -> tuple[Image.Image, Image.Image]:
    """复刻 ``geetest.test.ts:4-29``：LCG 噪声背景 + 切走并暗化的缺口。"""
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


def _png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _data_url(image: Image.Image) -> str:
    return "data:image/png;base64," + base64.b64encode(_png(image)).decode("ascii")


def _images_payload(background: Image.Image, piece: Image.Image, top: int = _TOP) -> dict[str, Any]:
    return {
        "bg": _data_url(background),
        "piece": _data_url(piece),
        "bgUrl": None,
        "pieceUrl": None,
        "top": top,
    }


def _geometry(
    *,
    image_x: float = 0.0,
    piece_x: float = 0.0,
    track_width: float = float(_BG_W),
) -> dict[str, Any]:
    return {
        geetest_solver.PUZZLE_IMAGE: {
            "x": image_x,
            "y": 0.0,
            "width": float(_BG_W),
            "height": float(_BG_H),
        },
        geetest_solver.PIECE_IMAGE: {
            "x": piece_x,
            "y": float(_TOP),
            "width": float(_PIECE_W),
            "height": float(_PIECE_H),
        },
        geetest_solver.HANDLE: {"x": 0.0, "y": 80.0, "width": 30.0, "height": 20.0},
        geetest_solver.TRACK: {"x": 0.0, "y": 80.0, "width": track_width, "height": 20.0},
    }


_REFRESH_BOX = {"x": 140.0, "y": 80.0, "width": 20.0, "height": 20.0}
_REFRESH_CENTER = (150.0, 90.0)


# ---------------------------------------------------------------- fake page


class _Series:
    """按调用序号取值；次数用完后停在最后一帧。"""

    def __init__(self, values: Any) -> None:
        self._values = list(values) if isinstance(values, list) else [values]
        self.calls = 0

    def take(self) -> Any:
        value = self._values[min(self.calls, len(self._values) - 1)]
        self.calls += 1
        return value


class _FakeMouse:
    def __init__(self) -> None:
        self.moves: list[tuple[float, float, int]] = []
        self.clicks: list[tuple[float, float]] = []
        self.downs = 0
        self.ups = 0
        self.pressed = False
        self.x = 0.0
        self.y = 0.0
        self.on_up: Any = None

    async def move(self, x: float, y: float, steps: int = 1) -> None:
        self.moves.append((x, y, steps))
        self.x, self.y = x, y

    async def down(self) -> None:
        self.downs += 1
        self.pressed = True

    async def up(self) -> None:
        if not self.pressed:
            raise AssertionError("mouse.up() 之前没有 mouse.down()")
        self.pressed = False
        self.ups += 1
        if self.on_up is not None:
            self.on_up(self)

    async def click(self, x: float, y: float, **kwargs: Any) -> None:
        self.clicks.append((x, y))
        self.x, self.y = x, y


class _FakeResponse:
    def __init__(self, body: bytes) -> None:
        self._body = body

    async def body(self) -> bytes:
        return self._body


class _FakeRequest:
    def __init__(self, page: _FakePage) -> None:
        self._page = page

    async def get(self, url: str) -> _FakeResponse:
        self._page.request_calls.append(url)
        body = self._page.downloads.get(url)
        if body is None:
            raise RuntimeError(f"404 {url}")
        return _FakeResponse(body)


class _FakeLocator:
    def __init__(self, page: _FakePage, selector: str) -> None:
        self._page = page
        self._selector = selector

    @property
    def first(self) -> _FakeLocator:
        return self

    async def text_content(self, **kwargs: Any) -> str:
        self._page.locator_calls.append((self._selector, kwargs))
        if self._page.tip_error is not None:
            raise self._page.tip_error
        return self._page.tips.take()


class _FakePage:
    """只实现求解器声明的那几个能力；其它属性访问直接失败。"""

    def __init__(
        self,
        *,
        boxes: dict[str, Any] | None = None,
        images: Any = None,
        verified: bool = False,
        drag_results: list[bool] | None = None,
        screenshot: Any = None,
        downloads: dict[str, bytes] | None = None,
        tips: Any = "",
        tip_error: Exception | None = None,
        widget: Any = None,
    ) -> None:
        self._boxes = {key: _Series(value) for key, value in (boxes or {}).items()}
        self._images = _Series(images if images is not None else {})
        self._verified = bool(verified)
        self._drag_results = drag_results
        self._solved_after_drag = False
        self._screenshot = _Series(screenshot) if screenshot is not None else None
        self.downloads = downloads or {}
        self.tips = _Series(tips)
        self.tip_error = tip_error
        self._widget = _Series(
            widget if widget is not None else {"visible": False, "initializing": False}
        )
        self.mouse = _FakeMouse()
        if drag_results is not None:
            self.mouse.on_up = self._record_drag
        self.request = _FakeRequest(self)
        self.evaluations: list[tuple[str, object]] = []
        self.box_reads: list[str] = []
        self.screenshot_calls: list[dict[str, Any]] = []
        self.request_calls: list[str] = []
        self.locator_calls: list[tuple[str, dict[str, Any]]] = []
        self.success_probes = 0

    def _record_drag(self, mouse: _FakeMouse) -> None:
        results = self._drag_results or [False]
        index = min(mouse.ups - 1, len(results) - 1)
        self._solved_after_drag = bool(results[index])

    @property
    def solved(self) -> bool:
        return self._solved_after_drag if self._drag_results is not None else self._verified

    @property
    def image_reads(self) -> int:
        """取图探针（``evaluate`` 的 arg 是超时毫秒数）被调用了几次。"""
        return sum(1 for _, arg in self.evaluations if isinstance(arg, int))

    async def evaluate(self, expression: str, arg: object = None) -> object:
        self.evaluations.append((expression, arg))
        if "geetest-images" in expression:
            assert isinstance(arg, int), "取图探针需要超时毫秒数"
            return self._images.take()
        if "geetest-success" in expression:
            self.success_probes += 1
            return {"verified": self.solved}
        if "geetest-widget" in expression:
            return self._widget.take()
        if "geetest-box" in expression:
            assert isinstance(arg, str), "几何探针需要选择器字符串"
            self.box_reads.append(arg)
            series = self._boxes.get(arg)
            if series is None:
                return None
            value = series.take()
            # 用例可以传 callable，按"第几次读"动态返回几何：这样才测得出
            # "连续两次稳定"与"取图后重读"（静态序列会被前面的采样吃光）。
            return value(self) if callable(value) else value
        raise AssertionError(f"未预期的 evaluate 脚本: {expression!r}")

    async def screenshot(self, **kwargs: Any) -> bytes:
        self.screenshot_calls.append(kwargs)
        if self._screenshot is None:
            raise AssertionError("本用例不应调用 page.screenshot")
        return self._screenshot.take()

    def locator(self, selector: str) -> _FakeLocator:
        return _FakeLocator(self, selector)

    def __getattr__(self, name: str) -> object:
        if name.startswith("__"):
            raise AttributeError(name)
        raise AssertionError(f"求解器不应访问 page.{name}")


def _slide_page(*, boxes: dict[str, Any] | None = None, **kwargs: Any) -> _FakePage:
    """一页几何齐全、图可读、拖对就通过的 GeeTest v4。"""
    background, piece = _lcg_pair()
    merged: dict[str, Any] = {**_geometry()}
    merged.update(boxes or {})
    kwargs.setdefault("images", _images_payload(background, piece))
    kwargs.setdefault("drag_results", [True])
    return _FakePage(boxes=merged, **kwargs)


# ---------------------------------------------------------------- 挂载 / 拖动


def test_already_verified_is_ok_without_touching_the_page() -> None:
    """``geetest.ts:49``：首轮就已通过时立即返回，不点按钮、不取图。"""
    page = _FakePage(verified=True)
    assert run(geetest_solver.solve_geetest(page, Budget(1_000))) == "ok"
    assert page.success_probes == 1
    assert page.box_reads == []
    assert page.mouse.moves == [] and page.mouse.clicks == []
    assert page.screenshot_calls == []


def test_verify_button_is_clicked_once_then_the_piece_is_dragged() -> None:
    """``geetest.ts:53-56`` 只点一次验证按钮；``:102-112`` 的拖动事件序列。"""
    page = _slide_page(
        boxes={geetest_solver.VERIFY_BUTTON: {"x": 10.0, "y": 10.0, "width": 100.0, "height": 40.0}}
    )
    assert run(geetest_solver.solve_geetest(page, Budget(5_000), poll_ms=1)) == "ok"
    # 验证按钮只点一次，且点的是可见盒子的中心（10+100/2, 10+40/2）。
    assert page.mouse.clicks == [(60.0, 30.0)]
    # move(手柄中心) → down → move(中心 + 93, steps=1) → up。
    assert page.mouse.moves[0] == (*_HANDLE_CENTER, 1)
    assert page.mouse.moves[-1] == (_DRAG_END, _HANDLE_CENTER[1], 1)
    assert page.mouse.downs == 1 and page.mouse.ups == 1
    assert page.mouse.pressed is False


def test_geometry_is_reread_after_the_images_are_sampled() -> None:
    """``geetest.ts:86-89``：弹窗取图期间还在动，距离必须用取图后的几何。

    几何按"取图发生过没有"动态返回：就绪窗口两次采样都看到 ``x=0``（因此稳定），
    取图之后 ``x`` 才变成 10。gap = 10 + 93 = 103 → 终点 15 + 103 = 118；若实现沿用
    取图前的旧盒子，终点会是 108。删掉重读逻辑这条测试必红。
    """

    def moved_after_sampling(page: _FakePage) -> dict[str, Any]:
        x = 0.0 if page.image_reads == 0 else 10.0
        return {"x": x, "y": 0.0, "width": float(_BG_W), "height": float(_BG_H)}

    page = _slide_page(boxes={geetest_solver.PUZZLE_IMAGE: [moved_after_sampling]})
    assert run(geetest_solver.solve_geetest(page, Budget(5_000), poll_ms=1, max_attempts=1)) == "ok"
    assert page.mouse.moves[-1] == (118.0, _HANDLE_CENTER[1], 1)


def test_geometry_must_be_stable_across_two_samples() -> None:
    """``geetest.ts:64-80``：三 box 要连续两次采样一致（每字段差 <0.5px）才开拖。

    就绪窗口前两次采样故意差 25px：第一次读到 5、第二次读到 30，必须再采一次确认
    30 稳定后才拖动。若实现只看一次采样，这一用例的采样计数与终点都会错。
    """

    def settling_puzzle(page: _FakePage) -> dict[str, Any]:
        reads = page.box_reads.count(geetest_solver.PUZZLE_IMAGE)
        x = 5.0 if reads <= 2 else 30.0
        return {"x": x, "y": 0.0, "width": float(_BG_W), "height": float(_BG_H)}

    page = _slide_page(boxes={geetest_solver.PUZZLE_IMAGE: [settling_puzzle]})
    assert run(geetest_solver.solve_geetest(page, Budget(5_000), poll_ms=1, max_attempts=1)) == "ok"
    # 挂载窗口 1 次 + 就绪窗口 3 次（两次不稳定的 + 一次确认）+ 取图后重读 1 次。
    assert page.box_reads.count(geetest_solver.PUZZLE_IMAGE) == 5
    # 用的是稳定后的 x=30：gap = 30 + 93 = 123 → 终点 15 + 123 = 138。
    assert page.mouse.moves[-1] == (138.0, _HANDLE_CENTER[1], 1)


# ---------------------------------------------------------------- 结果窗口 / 重试


def test_wrong_answer_refreshes_and_retries_until_success() -> None:
    """``geetest.ts:114-131``：答错 → 点刷新 → 重算 → 第三轮通过。"""
    page = _slide_page(
        boxes={geetest_solver.REFRESH: _REFRESH_BOX},
        drag_results=[False, False, True],
        tips="Try again",
    )
    assert (
        run(geetest_solver.solve_geetest(page, Budget(5_000), poll_ms=1, refresh_settle_ms=1))
        == "ok"
    )
    assert page.mouse.ups == 3
    # 前两轮各点一次刷新；成功之后不再点。
    assert page.mouse.clicks == [_REFRESH_CENTER, _REFRESH_CENTER]
    assert page.image_reads == 3  # 每轮都重新取图、重新匹配


def test_wrong_answer_without_refresh_button_is_captcha_required() -> None:
    """``geetest.ts:127-128``：找不到刷新钮就交回人工；``:122`` 的 /incorrect/i。"""
    page = _slide_page(drag_results=[False], tips="Incorrect")
    budget = Budget(5_000)
    assert run(geetest_solver.solve_geetest(page, budget, poll_ms=1)) == "captcha-required"
    assert page.mouse.ups == 1
    assert page.mouse.clicks == []
    assert budget.remaining() > 4_000


def test_exhausted_budget_is_timeout_without_refreshing() -> None:
    """预算耗尽报 ``timeout``，且不再点刷新（``:62`` 的循环条件先看 deadline）。"""
    page = _slide_page(boxes={geetest_solver.REFRESH: _REFRESH_BOX}, drag_results=[False], tips="")
    budget = Budget(400)
    assert run(geetest_solver.solve_geetest(page, budget, poll_ms=1)) == "timeout"
    assert page.mouse.ups == 1
    assert page.mouse.clicks == []
    assert budget.remaining() == 0


@pytest.mark.parametrize(
    "boxes",
    [
        # gap = 0 + 93 - 200 = -107 < 0
        {geetest_solver.PIECE_IMAGE: {"x": 200.0, "y": 15.0, "width": 30.0, "height": 30.0}},
        # gap = 0 + 93 + 50 = 143 > 轨道余量 160-30+2 = 132
        {geetest_solver.PIECE_IMAGE: {"x": -50.0, "y": 15.0, "width": 30.0, "height": 30.0}},
    ],
)
def test_impossible_distance_is_retried_and_counts_as_an_attempt(boxes: dict[str, Any]) -> None:
    """``geetest.ts:98``：距离非法 → ``continue``，不拖、不刷新，但烧掉一次机会。"""
    page = _slide_page(boxes={**boxes, geetest_solver.REFRESH: _REFRESH_BOX})
    assert run(geetest_solver.solve_geetest(page, Budget(5_000), poll_ms=1, max_attempts=2)) == (
        "captcha-required"
    )
    assert page.mouse.moves == [] and page.mouse.downs == 0 and page.mouse.ups == 0
    assert page.mouse.clicks == []
    assert page.image_reads == 2  # 两轮都重新取图 → 确实计入了尝试次数


def test_missing_geometry_is_captcha_required_without_burning_attempts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``geetest.ts:81``：三个盒子缺一个就放弃，不空转满预算。"""
    monkeypatch.setattr(geetest_solver, "_DISCOVERY_MS", 20)
    monkeypatch.setattr(geetest_solver, "_READY_MS", 20)
    page = _FakePage(boxes={})
    budget = Budget(5_000)
    assert run(geetest_solver.solve_geetest(page, budget, poll_ms=1)) == "captcha-required"
    assert page.mouse.moves == [] and page.mouse.clicks == []
    assert page.screenshot_calls == []
    assert budget.remaining() > 4_000


def test_result_tip_failure_does_not_prevent_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``.geetest_result_tips`` 读失败（元素被拆掉/超时）只当作"没有失败提示"。"""
    monkeypatch.setattr(geetest_solver, "_RESULT_WINDOW_MS", 5)
    monkeypatch.setattr(geetest_solver, "_RESULT_POLL_MS", 1)
    page = _slide_page(
        boxes={geetest_solver.REFRESH: _REFRESH_BOX},
        drag_results=[False, True],
        tip_error=RuntimeError("element is not attached"),
    )
    assert (
        run(geetest_solver.solve_geetest(page, Budget(5_000), poll_ms=1, refresh_settle_ms=1))
        == "ok"
    )
    assert page.mouse.ups == 2


# ---------------------------------------------------------------- 取图三级降级


def test_images_fall_back_to_request_get_and_resize_to_the_css_box() -> None:
    """二级：canvas 被污染时用 ``page.request.get`` 拿原始字节，再按 CSS 尺寸缩放。"""
    background, piece = _lcg_pair()
    background_2x = background.resize((_BG_W * 2, _BG_H * 2), Image.Resampling.NEAREST)
    piece_2x = piece.resize((_PIECE_W * 2, _PIECE_H * 2), Image.Resampling.NEAREST)
    page = _slide_page(
        images={
            "bg": None,
            "piece": None,
            "bgUrl": "https://cdn.test/bg.png",
            "pieceUrl": "https://cdn.test/piece.png",
            "top": _TOP,
        },
        downloads={
            "https://cdn.test/bg.png": _png(background_2x),
            "https://cdn.test/piece.png": _png(piece_2x),
        },
    )
    assert run(geetest_solver.solve_geetest(page, Budget(5_000), poll_ms=1)) == "ok"
    assert page.request_calls == ["https://cdn.test/bg.png", "https://cdn.test/piece.png"]
    assert page.screenshot_calls == []
    assert page.mouse.moves[-1] == (_DRAG_END, _HANDLE_CENTER[1], 1)


def test_screenshot_fallback_requests_css_scale_and_resizes_dpr2() -> None:
    """三级：截图兜底必须显式 ``scale="css"``，DPR=2 时先 resize 回 CSS 尺寸。

    缺口在 CSS x=100。按 CSS 尺寸分析 → ``find_geetest_notch`` 给出 100-15=85
    （2× 图降采样后是 86）；若直接按 320 宽分析，缺口会被读成 200，拖动距离变成
    ~92.5（终点 107.5），落在下面的区间之外。
    """
    crop = Image.new("L", (_BG_W, _BG_H), 210)
    pixels = crop.load()
    for y in range(_BG_H):
        for x in range(100, 108):
            pixels[x, y] = 40
    page = _slide_page(
        images={"bg": None, "piece": None, "bgUrl": None, "pieceUrl": None, "top": None},
        screenshot=_png(crop.resize((_BG_W * 2, _BG_H * 2), Image.Resampling.NEAREST)),
    )
    assert run(geetest_solver.solve_geetest(page, Budget(5_000), poll_ms=1)) == "ok"
    call = page.screenshot_calls[0]
    assert call["scale"] == "css"
    assert call["clip"] == {"x": 0.0, "y": 0.0, "width": float(_BG_W), "height": float(_BG_H)}
    assert 98.0 <= page.mouse.moves[-1][0] <= 104.0
    assert page.request_calls == []


# ---------------------------------------------------------------- 鼠标释放


def test_mouse_is_released_when_the_drag_move_fails() -> None:
    """``geetest.ts:106-112``：``up()`` 在 finally 里，移动抛错也必须释放。"""
    page = _slide_page()
    original = page.mouse.move
    calls = {"n": 0}

    async def failing_move(x: float, y: float, steps: int = 1) -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("pointer lost")
        await original(x, y, steps)

    page.mouse.move = failing_move  # type: ignore[method-assign]
    assert run(geetest_solver.solve_geetest(page, Budget(5_000), poll_ms=1)) == "captcha-required"
    assert page.mouse.ups == 1
    assert page.mouse.pressed is False


# ---------------------------------------------------------------- 成功判据


def test_success_probe_matches_the_source_predicate() -> None:
    """``geetest.ts:326-334``：必须逐字使用可见性判据，而不是"节点存在"。"""
    page = _FakePage(verified=False)
    assert run(geetest_solver.is_geetest_solved(page)) is False
    script = page.evaluations[-1][0]
    assert ".geetest_captcha.geetest_lock_success" in script
    assert ".geetest_holder.geetest_success" in script
    assert ".gt_success" in script
    assert ".geetest_success_radar_tip" in script
    assert "getClientRects().length > 0" in script
    assert 'visibility !== "hidden"' in script


def test_success_probe_failure_is_not_success() -> None:
    """页面读不到（导航中）时判否，绝不当成通过。"""

    class _Broken:
        async def evaluate(self, expression: str, arg: object = None) -> object:
            raise RuntimeError("Execution context was destroyed")

    assert run(geetest_solver.is_geetest_solved(_Broken())) is False


# ---------------------------------------------------------------- 挂载探测


def test_dom_only_probes_stay_in_the_isolated_world() -> None:
    """GeeTest 的探针只读 DOM/canvas，不碰页面 JS 对象，因此都不该带 ``mw:``。"""
    page = _FakePage(verified=True)
    assert run(geetest_solver.is_geetest_solved(page)) is True
    assert run(geetest_solver.has_geetest_slide(page, Budget(1_000))) is False
    assert page.evaluations
    assert all(not expression.startswith("mw:") for expression, _ in page.evaluations)


def test_has_geetest_slide_detects_a_visible_widget_immediately() -> None:
    page = _FakePage(widget={"visible": True, "initializing": False})
    assert run(geetest_solver.has_geetest_slide(page, Budget(1_000))) is True
    assert page.box_reads == []


def test_has_geetest_slide_ignores_links_and_prose() -> None:
    """``geetest.ts:351-352``：没有 SDK 初始化迹象时，文档里出现 geetest 字样也不算。"""
    page = _FakePage(widget={"visible": False, "initializing": False})
    budget = Budget(5_000)
    assert run(geetest_solver.has_geetest_slide(page, budget, discover_ms=5_000)) is False
    assert page.box_reads == []
    assert budget.remaining() > 4_000


def test_has_geetest_slide_waits_for_the_sdk_to_mount(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(geetest_solver, "_WIDGET_POLL_MS", 1)
    page = _FakePage(
        widget={"visible": False, "initializing": True},
        boxes={
            geetest_solver.WIDGET_ENTRY: [
                None,
                None,
                {"x": 0.0, "y": 0.0, "width": 100.0, "height": 40.0},
            ]
        },
    )
    assert run(geetest_solver.has_geetest_slide(page, Budget(1_000), discover_ms=500)) is True


def test_has_geetest_slide_is_bounded_by_the_discovery_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(geetest_solver, "_WIDGET_POLL_MS", 1)
    page = _FakePage(widget={"visible": False, "initializing": True})
    started = time.monotonic()
    assert run(geetest_solver.has_geetest_slide(page, Budget(5_000), discover_ms=30)) is False
    assert time.monotonic() - started < 0.5
