"""``solve_embedded``：只在 HTML 预筛命中时才允许碰页面。

GeeTest 不是独立的 ``ChallengeType``，检测器会把它判成 ``none``；因此这条路必须在
**看页面之前**用 HTML 里的标记做一次预筛。普通页面多一次 ``evaluate`` 就是性能
回退，``test_no_marker_never_touches_the_page`` 是这条红线的守卫。
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from src.services.challenge.budget import Budget
from src.services.challenge.solvers import embedded as embedded_channel


class FakePage:
    """只记录页面调用：预筛未命中时这里必须保持为空。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    async def evaluate(self, script: str, arg: object = None) -> object:
        self.calls.append((script, arg))
        return None


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def install(
    monkeypatch: pytest.MonkeyPatch,
    *,
    found: bool = True,
    resolution: str = "ok",
) -> dict[str, Any]:
    """换掉唯一一项 embedded 求解器，并记录它拿到的预算。"""
    seen: dict[str, Any] = {"has_calls": 0, "solve_calls": 0}

    async def has_widget(page: Any, budget: Budget) -> bool:
        seen["has_calls"] += 1
        seen["has_budget"] = budget
        return found

    async def solve(page: Any, budget: Budget) -> str:
        seen["solve_calls"] += 1
        seen["solve_budget"] = budget
        return resolution

    monkeypatch.setattr(embedded_channel, "EMBEDDED_SOLVERS", (("fake", has_widget, solve),))
    return seen


def test_no_marker_never_touches_the_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """没有 GeeTest 标记时立即报 ``ok``（未尝试），一次页面调用都不能发生。"""
    seen = install(monkeypatch)
    page = FakePage()

    result = run(embedded_channel.solve_embedded(page, Budget(1_000), "<html>plain</html>"))

    assert result == "ok"
    assert page.calls == []
    assert seen["has_calls"] == 0
    assert seen["solve_calls"] == 0


@pytest.mark.parametrize(
    "html",
    [
        '<script src="https://static.geetest.com/static/js/gt.0.5.0.js"></script>',
        '<div class="gt_container"></div>',
        "<script>initGeetest4({ captchaId: 'x' }, cb)</script>",
        "<script>INITGEETEST({})</script>",
    ],
)
def test_marker_is_case_insensitive(monkeypatch: pytest.MonkeyPatch, html: str) -> None:
    """三种标记、任意大小写都算命中。"""
    seen = install(monkeypatch)

    result = run(embedded_channel.solve_embedded(FakePage(), Budget(1_000), html))

    assert result == "ok"
    assert seen["has_calls"] == 1
    assert seen["solve_calls"] == 1


def test_marker_without_a_widget_is_not_attempted(monkeypatch: pytest.MonkeyPatch) -> None:
    """HTML 提到 GeeTest 但页面里没有 widget：不调用求解器，仍报 ``ok``。"""
    seen = install(monkeypatch, found=False)

    result = run(
        embedded_channel.solve_embedded(
            FakePage(), Budget(1_000), '<script src="/geetest/gt.js"></script>'
        )
    )

    assert result == "ok"
    assert seen["has_calls"] == 1
    assert seen["solve_calls"] == 0


def test_uses_the_callers_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """发现与求解必须共用同一个预算，不能在这里新建。"""
    seen = install(monkeypatch)
    budget = Budget(1_000)

    run(embedded_channel.solve_embedded(FakePage(), budget, "gt_container"))

    assert seen["has_budget"] is budget
    assert seen["solve_budget"] is budget


@pytest.mark.parametrize("resolution", ["captcha-required", "timeout"])
def test_non_ok_resolution_passes_through(monkeypatch: pytest.MonkeyPatch, resolution: str) -> None:
    """求解器说需要人工/超时就原样返回，不在这里改写。"""
    install(monkeypatch, resolution=resolution)

    result = run(embedded_channel.solve_embedded(FakePage(), Budget(1_000), "gt_container"))

    assert result == resolution
