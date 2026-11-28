"""Cloudflare A/B/C/D 四段点击链路的离线测试。

全部用 fake page/frame/handle：不启动浏览器，也不 import playwright。fake 同时记录
"点了哪一段"和"创建/释放了几个句柄"，因此除了分段行为，还能锁住句柄不泄漏。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any

import pytest

from src.services.challenge.budget import Budget
from src.services.challenge.waiters.cloudflare_click import click_cloudflare

CF_FRAME_URL = "https://challenges.cloudflare.com/cdn-cgi/challenge-platform/h/b/turnstile?x=1"
CF_PLATFORM_URL = "https://example.test/cdn-cgi/challenge-platform/h/b/orchestrate"
PLAIN_URL = "https://example.test/iframe"

SELECTORS = [
    '[role="checkbox"]',
    "role=checkbox",
    ".ctp-checkbox-label",
    "label",
    'input[type="checkbox"]',
    "#challenge-stage div",
    ".cb-i",
]


def run(coro: Any) -> Any:
    return asyncio.run(coro)


@dataclass
class _Click:
    name: str
    timeout: int | None
    force: bool
    position: dict[str, float] | None


@dataclass
class _Hover:
    position: dict[str, float] | None
    timeout: int | None


@dataclass
class _Recorder:
    """一次调用内所有 fake 共用的账本。"""

    created: int = 0
    disposed: int = 0
    names: list[str] = field(default_factory=list)
    clicks: list[_Click] = field(default_factory=list)
    hovers: list[_Hover] = field(default_factory=list)
    presses: list[str] = field(default_factory=list)
    visibility_checks: int = 0
    visibility_timeouts: list[int | None] = field(default_factory=list)
    scripts: list[str] = field(default_factory=list)
    bounding_box_calls: int = 0


class _Handle:
    """既模拟 JSHandle 又模拟 ElementHandle 的 fake。

    ``element=False`` 用于 ``evaluateHandle`` 返回的数组句柄（``as_element()`` 为 None）；
    其余句柄同时具备 element 能力，与 Playwright 里 ElementHandle 继承 JSHandle 一致。
    """

    def __init__(
        self,
        rec: _Recorder,
        *,
        name: str = "handle",
        element: bool = True,
        props: dict[str, _Handle] | None = None,
        child: _Handle | None = None,
        visible: bool = False,
        box: dict[str, float] | None = None,
    ) -> None:
        self.rec = rec
        self.name = name
        self._element = element
        self._props = props or {}
        self._child = child
        self._visible = visible
        self._box = box
        self.dispose_calls = 0
        rec.created += 1
        rec.names.append(name)

    def as_element(self) -> _Handle | None:
        return self if self._element else None

    async def get_properties(self) -> dict[str, _Handle]:
        return dict(self._props)

    async def evaluate_handle(self, script: str) -> _Handle | None:
        self.rec.scripts.append(script)
        return self._child

    async def is_visible(self, timeout: int | None = None) -> bool:
        self.rec.visibility_checks += 1
        self.rec.visibility_timeouts.append(timeout)
        return self._visible

    async def click(
        self,
        timeout: int | None = None,
        force: bool = False,
        position: dict[str, float] | None = None,
    ) -> None:
        self.rec.clicks.append(_Click(self.name, timeout, force, position))

    async def hover(
        self,
        position: dict[str, float] | None = None,
        timeout: int | None = None,
    ) -> None:
        self.rec.hovers.append(_Hover(position, timeout))

    async def bounding_box(self) -> dict[str, float] | None:
        self.rec.bounding_box_calls += 1
        return self._box

    async def dispose(self) -> None:
        self.dispose_calls += 1
        self.rec.disposed += 1


class _Locator:
    def __init__(self, rec: _Recorder, frame: _Frame, selector: str) -> None:
        self.rec = rec
        self.frame = frame
        self.selector = selector

    @property
    def first(self) -> _Locator:
        return self

    async def is_visible(self, timeout: int | None = None) -> bool:
        self.rec.visibility_checks += 1
        self.rec.visibility_timeouts.append(timeout)
        return bool(self.frame.visible.get(self.selector, False))

    async def click(
        self,
        timeout: int | None = None,
        force: bool = False,
        position: dict[str, float] | None = None,
    ) -> None:
        self.rec.clicks.append(_Click(self.selector, timeout, force, position))


class _Frame:
    def __init__(
        self,
        rec: _Recorder,
        url: str = PLAIN_URL,
        *,
        roots: list[_Handle] | None = None,
        evaluate_error: Exception | None = None,
        visible: dict[str, bool] | None = None,
        frame_element: _Handle | None = None,
        frame_element_error: Exception | None = None,
    ) -> None:
        self.rec = rec
        self.url = url
        self.roots = roots
        self.evaluate_error = evaluate_error
        self.visible = visible or {}
        self.frame_element_handle = frame_element
        self.frame_element_error = frame_element_error
        self.evaluate_calls = 0
        self.locator_calls: list[str] = []

    async def evaluate_handle(self, script: str) -> _Handle | None:
        self.evaluate_calls += 1
        self.rec.scripts.append(script)
        if self.evaluate_error is not None:
            raise self.evaluate_error
        if self.roots is None:
            return None
        props = {str(index): handle for index, handle in enumerate(self.roots)}
        return _Handle(self.rec, name="roots", element=False, props=props)

    def locator(self, selector: str) -> _Locator:
        self.locator_calls.append(selector)
        return _Locator(self.rec, self, selector)

    async def frame_element(self) -> _Handle | None:
        if self.frame_element_error is not None:
            raise self.frame_element_error
        return self.frame_element_handle


class _Keyboard:
    def __init__(self, rec: _Recorder) -> None:
        self.rec = rec

    async def press(self, key: str) -> None:
        self.rec.presses.append(key)


class _Page:
    def __init__(
        self,
        rec: _Recorder,
        *,
        frames: list[_Frame] | None = None,
        main_frame: _Frame | None = None,
        title: str | list[str] = "",
        html: str | list[str] = "",
    ) -> None:
        self.rec = rec
        self._frames = list(frames or [])
        self.main_frame = main_frame
        self._titles = title if isinstance(title, list) else [title]
        self._htmls = html if isinstance(html, list) else [html]
        self.title_calls = 0
        self.content_calls = 0
        self.frames_reads = 0
        self.keyboard = _Keyboard(rec)

    @property
    def frames(self) -> list[_Frame]:
        self.frames_reads += 1
        return list(self._frames)

    async def title(self) -> str:
        self.title_calls += 1
        return self._titles[min(self.title_calls - 1, len(self._titles) - 1)]

    async def content(self) -> str:
        self.content_calls += 1
        return self._htmls[min(self.content_calls - 1, len(self._htmls) - 1)]


def _checkbox(rec: _Recorder, *, visible: bool = True, name: str = "checkbox") -> _Handle:
    return _Handle(rec, name=name, visible=visible)


def _shadow_root(rec: _Recorder, *, child: _Handle | None = None) -> _Handle:
    return _Handle(rec, name="shadow-root", child=child)


def _frame_element(rec: _Recorder, box: dict[str, float] | None) -> _Handle:
    return _Handle(rec, name="frame-element", box=box)


def _assert_no_leaks(rec: _Recorder) -> None:
    assert rec.disposed == rec.created


# ---------------------------------------------------------------- 挑战帧识别


def test_non_challenge_frames_are_skipped():
    rec = _Recorder()
    plain = _Frame(
        rec,
        PLAIN_URL,
        roots=[_shadow_root(rec, child=_checkbox(rec))],
    )
    page = _Page(rec, frames=[plain])
    assert run(click_cloudflare(page, Budget(5000), allow_keyboard=False)) is None
    assert plain.evaluate_calls == 0
    assert plain.locator_calls == []
    assert rec.clicks == []


def test_either_challenge_url_marker_matches():
    for url in (CF_FRAME_URL, CF_PLATFORM_URL):
        rec = _Recorder()
        frame = _Frame(rec, url, roots=[_shadow_root(rec, child=_checkbox(rec))])
        page = _Page(rec, frames=[frame])
        assert run(click_cloudflare(page, Budget(5000))) == "a"


def test_main_frame_is_never_touched():
    rec = _Recorder()
    main = _Frame(rec, CF_FRAME_URL, roots=[_shadow_root(rec, child=_checkbox(rec))])
    page = _Page(rec, frames=[main], main_frame=main)
    created_before = rec.created
    assert run(click_cloudflare(page, Budget(5000), allow_keyboard=False)) is None
    assert main.evaluate_calls == 0
    assert rec.created == created_before


# ---------------------------------------------------------------- A 段


def test_a_clicks_the_visible_shadow_checkbox():
    rec = _Recorder()
    frame = _Frame(rec, CF_FRAME_URL, roots=[_shadow_root(rec, child=_checkbox(rec))])
    page = _Page(rec, frames=[frame])

    assert run(click_cloudflare(page, Budget(5000))) == "a"
    assert rec.clicks == [_Click("checkbox", 2000, False, None)]
    assert any("shadowRootUnl" in script for script in rec.scripts)
    assert any("input[type=" in script for script in rec.scripts)
    # shadowRootUnl 是 forceScopeAccess 在 system principal 沙箱里补的，加 ``mw:``
    # 会切到页面世界反而读不到 closed shadow root。
    roots_script = next(script for script in rec.scripts if "shadowRootUnl" in script)
    assert not roots_script.startswith("mw:")
    _assert_no_leaks(rec)


def test_a_skips_invisible_or_missing_checkboxes_and_falls_to_b():
    rec = _Recorder()
    roots = [
        _shadow_root(rec, child=_checkbox(rec, visible=False)),
        _shadow_root(rec, child=None),
    ]
    frame = _Frame(
        rec,
        CF_FRAME_URL,
        roots=roots,
        visible={SELECTORS[0]: True},
    )
    page = _Page(rec, frames=[frame])

    assert run(click_cloudflare(page, Budget(5000))) == "b"
    assert [click.name for click in rec.clicks] == [SELECTORS[0]]
    _assert_no_leaks(rec)


def test_a_with_an_empty_shadow_root_falls_to_b():
    rec = _Recorder()
    frame = _Frame(rec, CF_FRAME_URL, roots=[], visible={SELECTORS[0]: True})
    page = _Page(rec, frames=[frame])

    assert run(click_cloudflare(page, Budget(5000))) == "b"
    assert rec.clicks == [_Click(SELECTORS[0], 1500, True, None)]
    _assert_no_leaks(rec)


# ---------------------------------------------------------------- B 段


def test_b_uses_the_first_visible_selector():
    rec = _Recorder()
    frame = _Frame(
        rec,
        CF_FRAME_URL,
        visible={SELECTORS[2]: True, SELECTORS[3]: True},
    )
    page = _Page(rec, frames=[frame])

    assert run(click_cloudflare(page, Budget(5000))) == "b"
    assert frame.locator_calls == SELECTORS[:3]
    assert rec.clicks == [_Click(SELECTORS[2], 1500, True, None)]
    assert rec.visibility_timeouts == [400, 400, 400]


def test_b_with_nothing_visible_falls_to_c():
    rec = _Recorder()
    element = _frame_element(rec, {"width": 100, "height": 60})
    frame = _Frame(rec, CF_FRAME_URL, frame_element=element)
    page = _Page(rec, frames=[frame])

    assert run(click_cloudflare(page, Budget(5000))) == "c"
    assert frame.locator_calls == SELECTORS
    _assert_no_leaks(rec)


# ---------------------------------------------------------------- C 段


def test_c_hovers_then_clicks_at_the_clamped_position():
    rec = _Recorder()
    element = _frame_element(rec, {"width": 100, "height": 60})
    frame = _Frame(rec, CF_FRAME_URL, frame_element=element)
    page = _Page(rec, frames=[frame])

    assert run(click_cloudflare(page, Budget(5000))) == "c"
    position = {"x": 15.0, "y": 30.0}
    assert rec.hovers == [_Hover(position, 1500)]
    assert rec.clicks == [_Click("frame-element", 1500, False, position)]
    assert element.dispose_calls == 1
    _assert_no_leaks(rec)


def test_c_clamps_x_for_wide_frames():
    rec = _Recorder()
    element = _frame_element(rec, {"width": 400, "height": 80})
    frame = _Frame(rec, CF_FRAME_URL, frame_element=element)
    page = _Page(rec, frames=[frame])

    assert run(click_cloudflare(page, Budget(5000))) == "c"
    assert rec.hovers[0].position == {"x": 24, "y": 40.0}


def test_c_without_a_bounding_box_falls_to_d():
    rec = _Recorder()
    element = _frame_element(rec, None)
    frame = _Frame(rec, CF_FRAME_URL, frame_element=element)
    page = _Page(rec, frames=[frame], title="Just a moment...")

    assert run(click_cloudflare(page, Budget(5000))) == "d"
    assert element.dispose_calls == 1
    _assert_no_leaks(rec)


# ---------------------------------------------------------------- D 段


def test_d_uses_keyboard_when_the_title_matches():
    rec = _Recorder()
    page = _Page(rec, title="Verify you are human")

    assert run(click_cloudflare(page, Budget(5000))) == "d"
    assert rec.presses == ["Tab", "Space"]
    assert page.title_calls == 2
    assert page.content_calls == 0


def test_d_uses_keyboard_when_the_html_matches():
    rec = _Recorder()
    page = _Page(rec, title="Example", html='<div id="challenge-form"></div>')

    assert run(click_cloudflare(page, Budget(5000))) == "d"
    assert rec.presses == ["Tab", "Space"]
    assert page.content_calls == 2


def test_d_stops_when_the_challenge_clears_during_the_tab_delay():
    rec = _Recorder()
    page = _Page(rec, title=["Just a moment...", "Example"], html="<html></html>")

    assert run(click_cloudflare(page, Budget(5000))) is None
    assert rec.presses == ["Tab"]


def test_keyboard_is_not_used_when_disabled():
    rec = _Recorder()
    page = _Page(rec, title="Just a moment...")

    assert run(click_cloudflare(page, Budget(5000), allow_keyboard=False)) is None
    assert rec.presses == []
    assert page.title_calls == 0
    assert page.content_calls == 0


# ---------------------------------------------------------------- 全失败 / 预算


def test_returns_none_when_every_segment_misses():
    rec = _Recorder()
    page = _Page(rec, title="Example", html="<html><body>ok</body></html>")

    assert run(click_cloudflare(page, Budget(5000))) is None
    assert rec.presses == []
    assert rec.clicks == []
    _assert_no_leaks(rec)


def test_expired_budget_never_touches_the_page():
    rec = _Recorder()
    frame = _Frame(rec, CF_FRAME_URL, roots=[_shadow_root(rec, child=_checkbox(rec))])
    page = _Page(rec, frames=[frame], title="Just a moment...")
    created_before = rec.created

    assert run(click_cloudflare(page, Budget(0))) is None
    assert page.frames_reads == 0
    assert page.title_calls == 0
    assert page.content_calls == 0
    assert rec.created == created_before
    assert rec.clicks == []
    assert rec.presses == []


def test_click_timeouts_shrink_with_the_remaining_budget():
    # 冻结 clock：remaining 固定，timeout 可精确断言。
    rec = _Recorder()
    frame = _Frame(rec, CF_FRAME_URL, roots=[_shadow_root(rec, child=_checkbox(rec))])
    page = _Page(rec, frames=[frame])
    assert run(click_cloudflare(page, Budget(600, clock=lambda: 0.0))) == "a"
    assert rec.clicks[0].timeout == 600


def test_b_timeouts_shrink_with_the_remaining_budget():
    rec = _Recorder()
    frame = _Frame(rec, CF_FRAME_URL, visible={SELECTORS[0]: True})
    page = _Page(rec, frames=[frame])

    assert run(click_cloudflare(page, Budget(300, clock=lambda: 0.0))) == "b"
    assert rec.visibility_timeouts == [300]
    assert rec.clicks[0].timeout == 300


# ---------------------------------------------------------------- 异常收敛 / 先行返回


def test_an_exception_in_a_still_lets_b_run(caplog: pytest.LogCaptureFixture):
    rec = _Recorder()
    frame = _Frame(
        rec,
        CF_FRAME_URL,
        evaluate_error=RuntimeError("boom"),
        visible={SELECTORS[0]: True},
    )
    page = _Page(rec, frames=[frame])

    with caplog.at_level(logging.DEBUG):
        assert run(click_cloudflare(page, Budget(5000))) == "b"

    assert "RuntimeError" in caplog.text
    assert "a" in caplog.text


def test_stops_at_the_first_frame_that_clicks():
    rec = _Recorder()
    first = _Frame(rec, CF_FRAME_URL, roots=[_shadow_root(rec, child=_checkbox(rec))])
    second = _Frame(rec, CF_PLATFORM_URL, roots=[_shadow_root(rec, child=_checkbox(rec))])
    page = _Page(rec, frames=[first, second])

    assert run(click_cloudflare(page, Budget(5000))) == "a"
    assert second.evaluate_calls == 0
    assert len(rec.clicks) == 1
