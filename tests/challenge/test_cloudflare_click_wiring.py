"""``wait_cloudflare`` 的点击回调接线测试。

点击链路本身在 ``test_cloudflare_click.py`` 里测；这里只锁"等待器何时、以什么
频率驱动回调"：

- 仍是挑战页 → 首次活跃观测立即尝试，之后按 ``click_interval_ms`` 节流；
- 回调抛异常只记日志，等待器继续轮询；
- 连续 ``stable_polls`` 次非挑战 → 立刻 ``ok``，之后不再点击；
- 预算耗尽 → ``timeout``，最多只点过一次。

用假时钟推进"已过去的毫秒"：只有 fake page 的 ``title()`` 会推进时钟，因此测试
既不依赖真实耗时，也能精确断言点击时间点（``poll_ms=1`` 只睡 1ms 真实时间）。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest

from src.services.challenge.budget import Budget
from src.services.challenge.waiters import wait_cloudflare
from tests.challenge.fixtures.cloudflare import CF_CHALLENGE_FORM

URL = "https://example.test/page"
CLEAN = "<html><head><title>Example</title></head><body><h1>Hello</h1></body></html>"


def run(coro: Any) -> Any:
    return asyncio.run(coro)


class _Clock:
    """毫秒刻度的假时钟：``Budget`` 与等待器都读它，测试手动推进。"""

    def __init__(self) -> None:
        self.now_ms = 0.0

    def __call__(self) -> float:
        return self.now_ms / 1000.0

    def advance(self, ms: float) -> None:
        self.now_ms += ms


class _FakePage:
    """按调用次数取值、取完后停在最后一帧的 fake page。"""

    def __init__(
        self,
        html: str | list[str],
        *,
        title: str | list[str],
        clock: _Clock,
        step_ms: float,
        url: str = URL,
    ) -> None:
        self.url = url
        self._html_steps = html if isinstance(html, list) else [html]
        self._title_steps = title if isinstance(title, list) else [title]
        self._clock = clock
        self._step_ms = step_ms
        self._html_index = 0
        self._title_index = 0
        self.title_calls = 0

    @staticmethod
    def _step(steps: list[Any], index: int) -> Any:
        return steps[min(index, len(steps) - 1)]

    async def content(self) -> str:
        value = self._step(self._html_steps, self._html_index)
        self._html_index += 1
        return value

    async def title(self) -> str:
        value = self._step(self._title_steps, self._title_index)
        self._title_index += 1
        self.title_calls += 1
        # 每次轮询推进假时钟：一轮 = step_ms 毫秒，预算按此耗尽。
        self._clock.advance(self._step_ms)
        return value

    async def wait_for_load_state(self, state: str = "load", **kwargs: object) -> None:
        return None

    async def goto(self, url: str, **kwargs: object) -> None:
        return None


def _wall_page(
    clock: _Clock, *, html: str = CF_CHALLENGE_FORM, title: str = "Just a moment..."
) -> _FakePage:
    """一直停在挑战页上的 fake page（每次轮询推进 10ms）。"""
    return _FakePage(html, title=title, clock=clock, step_ms=10)


def test_click_is_driven_while_active_and_throttled_by_interval(
    caplog: pytest.LogCaptureFixture,
):
    clock = _Clock()
    page = _wall_page(clock)
    clicks: list[int] = []

    async def click() -> str:
        clicks.append(round(clock.now_ms))
        return "b"

    with caplog.at_level(logging.DEBUG):
        result = run(
            wait_cloudflare(
                page,
                Budget(100, clock=clock),
                url=URL,
                poll_ms=1,
                click=click,
                click_interval_ms=25,
            )
        )

    assert result == "timeout"
    # 首次活跃观测立即尝试（源实现 lastClickAttempt 初值为 0），之后按间隔节流。
    assert clicks[0] == 10
    assert len(clicks) >= 2
    # 没有节流时每轮（10ms）都会点一次；有节流时相邻两次至少隔 25ms。
    assert all(later - earlier >= 25 for earlier, later in zip(clicks, clicks[1:], strict=False))
    assert len(clicks) <= 4
    # 段名只进 debug 日志，不影响 Resolution。
    assert "cloudflare click attempt: b" in caplog.text


def test_click_exception_keeps_the_waiter_polling(caplog: pytest.LogCaptureFixture):
    clock = _Clock()
    page = _wall_page(clock)
    clicks: list[int] = []

    async def click() -> None:
        clicks.append(round(clock.now_ms))
        raise RuntimeError("boom")

    with caplog.at_level(logging.DEBUG):
        result = run(
            wait_cloudflare(
                page,
                Budget(60, clock=clock),
                url=URL,
                poll_ms=1,
                click=click,
                click_interval_ms=10,
            )
        )

    assert result == "timeout"
    # 异常没有中断等待器：轮询继续，点击也被重复驱动。
    assert len(clicks) >= 2
    assert page.title_calls >= len(clicks)
    assert "RuntimeError" in caplog.text


def test_two_clean_polls_return_ok_and_stop_clicking():
    clock = _Clock()
    page = _FakePage(
        [CLEAN, CLEAN],
        title=["Just a moment...", "Example", "Example"],
        clock=clock,
        step_ms=10,
    )
    clicks: list[int] = []

    async def click() -> str:
        clicks.append(round(clock.now_ms))
        return "a"

    result = run(
        wait_cloudflare(
            page,
            Budget(500, clock=clock),
            url=URL,
            poll_ms=1,
            click=click,
            click_interval_ms=1,
        )
    )

    assert result == "ok"
    # 第一轮仍是挑战：点一次；随后两次干净观测直接 ok，不再点击。
    assert clicks == [10]


def test_exhausted_budget_returns_timeout_with_at_most_one_click():
    clock = _Clock()
    page = _wall_page(clock)
    clicks: list[int] = []

    async def click() -> None:
        clicks.append(round(clock.now_ms))

    result = run(
        wait_cloudflare(
            page,
            Budget(30, clock=clock),
            url=URL,
            poll_ms=1,
            click=click,
        )
    )

    assert result == "timeout"
    # 默认间隔 3000ms，30ms 预算内只来得及尝试一次（且必须尝试过）。
    assert len(clicks) == 1
