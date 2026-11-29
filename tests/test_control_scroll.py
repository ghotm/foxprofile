"""``PageController.scroll`` 的指针定位与 wheel/scrollBy 降级行为。

滚轮作用于指针下的滚动容器，给了 ``x``/``y`` 时必须先 ``mouse.move``；
``mouse.wheel`` 在部分 Firefox/Juggler 版本上不可用，降级为 ``window.scrollBy``，
两者都失败只返回 ``scrolled: False``，不抛异常。
"""

from __future__ import annotations

import asyncio

from src.services.browser.control import PageController


class FakeMouse:
    def __init__(self, fail_wheel: bool = False) -> None:
        self.fail_wheel = fail_wheel
        self.moves: list[tuple[float, float]] = []
        self.wheels: list[tuple[int, int]] = []

    async def move(self, x: float, y: float) -> None:
        self.moves.append((x, y))

    async def wheel(self, dx: int, dy: int) -> None:
        if self.fail_wheel:
            raise RuntimeError("wheel is not supported")
        self.wheels.append((dx, dy))


class FakePage:
    def __init__(self, fail_wheel: bool = False, fail_evaluate: bool = False) -> None:
        self.url = "about:blank"
        self.closed = False
        self.mouse = FakeMouse(fail_wheel=fail_wheel)
        self.fail_evaluate = fail_evaluate
        self.evaluate_calls: list[tuple[str, object]] = []

    def is_closed(self) -> bool:
        return self.closed

    async def title(self) -> str:
        return "T"

    async def evaluate(self, script: str, arg: object = None) -> None:
        self.evaluate_calls.append((script, arg))
        if self.fail_evaluate:
            raise RuntimeError("evaluate is not supported")


class FakeContext:
    def __init__(self, page: FakePage | None = None) -> None:
        self.pages = [page or FakePage()]

    async def new_page(self) -> FakePage:
        page = FakePage()
        self.pages.append(page)
        return page


def run(coro):
    return asyncio.run(coro)


def test_scroll_without_coordinates_does_not_move_the_mouse() -> None:
    ctx = FakeContext()
    c = PageController(ctx)

    result = run(c.scroll(dy=300))

    assert result == {"scrolled": True}
    assert ctx.pages[0].mouse.moves == []
    assert ctx.pages[0].mouse.wheels == [(0, 300)]
    assert ctx.pages[0].evaluate_calls == []


def test_scroll_moves_the_pointer_before_wheeling() -> None:
    ctx = FakeContext()
    c = PageController(ctx)

    result = run(c.scroll(dx=-100, dy=0, x=10, y=20))

    assert result == {"scrolled": True}
    assert ctx.pages[0].mouse.moves == [(10, 20)]
    assert ctx.pages[0].mouse.wheels == [(-100, 0)]


def test_scroll_falls_back_to_scroll_by_when_wheel_fails() -> None:
    ctx = FakeContext(FakePage(fail_wheel=True))
    c = PageController(ctx)

    result = run(c.scroll(dy=300, x=5, y=6))

    assert result == {"scrolled": True}
    # 指针仍先定位，再走 scrollBy 降级。
    assert ctx.pages[0].mouse.moves == [(5, 6)]
    assert ctx.pages[0].mouse.wheels == []
    assert ctx.pages[0].evaluate_calls == [("([dx, dy]) => window.scrollBy(dx, dy)", [0, 300])]


def test_scroll_reports_false_when_both_paths_fail() -> None:
    ctx = FakeContext(FakePage(fail_wheel=True, fail_evaluate=True))
    c = PageController(ctx)

    result = run(c.scroll(dy=300))

    assert result == {"scrolled": False}


def test_scroll_is_a_registered_action() -> None:
    ctx = FakeContext()
    c = PageController(ctx)

    assert run(c.dispatch("scroll", {"dy": 120})) == {"scrolled": True}
    assert ctx.pages[0].mouse.wheels == [(0, 120)]
