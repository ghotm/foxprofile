"""CAP（``cap-widget`` Web Component）求解器的离线测试。

fake page 只实现 ``evaluate`` 与 ``mouse.click``；未知属性访问直接抛
``AssertionError``，因此实现偏离契约（例如去碰 ``locator``/``content``）会立刻失败。
``evaluate`` 按脚本里的注释标记分流成四个探针：

* ``cap-state``：读所有可见 widget 的 token / ``solve`` / trigger 状态；
* ``cap-solve``：对指定 widget 调一次 ``solve()``；
* ``cap-trigger``：在 shadow root 里取 trigger 的中心坐标（真实实现随后点击）；
* ``cap-token``：按裸 index 读单个 widget 的 token，**不做可见性过滤**。

金标来源：``trawl/packages/tiers/src/solvers/cap.ts``

* ``:4-22`` 有界发现窗口（最多 3s、250ms 一次）；
* ``:36-39`` 只考虑可见 widget（仅发现/驱动阶段）；
* ``:42-48`` token 取 ``el.tokenValue || hidden.value``，字段名默认 ``cap-token``；
* ``:51-53`` 优先 ``solve()``（fire-and-forget）；
* ``:56-67`` 否则点 shadow 内的 ``.captcha-trigger, [part=trigger]``；
* ``:69-81`` 一次只轮询当前 widget 的 token，串行处理多个 widget；token 轮询按
  裸 index 取 widget，不查可见性。
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from src.services.challenge.budget import Budget
from src.services.challenge.solvers import cap as cap_solver
from src.services.challenge.solvers import solve_cap


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def _step(steps: list[Any], index: int) -> Any:
    return steps[min(index, len(steps) - 1)]


def _widget(
    index: int = 0,
    *,
    token: str = "",
    can_solve: bool = False,
    trigger: bool = False,
    disabled: bool = False,
) -> dict[str, object]:
    """模拟 ``_STATE_JS`` 返回的单个可见 widget 快照。"""
    return {
        "index": index,
        "hasToken": bool(token),
        "canSolve": can_solve,
        "hasTrigger": trigger,
        "triggerDisabled": disabled,
    }


def _state(*widgets: dict[str, object]) -> dict[str, object]:
    return {"widgets": list(widgets)}


NO_WIDGET = _state()

_UNSET = object()


class _FakeMouse:
    def __init__(self, events: list[tuple[object, ...]], error: Exception | None) -> None:
        self.clicks: list[tuple[float, float]] = []
        self._events = events
        self._error = error

    async def click(self, x: float, y: float) -> None:
        if self._error is not None:
            raise self._error
        self.clicks.append((x, y))
        self._events.append(("click", x, y))


class _FakePage:
    """只有 ``evaluate`` 与 ``mouse.click``；各探针结果按调用次数取值，取完停最后一帧。"""

    def __init__(
        self,
        states: list[dict[str, object]],
        *,
        tokens: list[object] | None = None,
        solve_result: object = True,
        solve_error: Exception | None = None,
        trigger_result: object = _UNSET,
        trigger_error: Exception | None = None,
        probe_error: Exception | None = None,
        click_error: Exception | None = None,
    ) -> None:
        self._states = states
        self._tokens = tokens if tokens is not None else [None]
        self._solve_result = solve_result
        self._solve_error = solve_error
        self._trigger_result = (
            {"x": 150.5, "y": 220.25} if trigger_result is _UNSET else trigger_result
        )
        self._trigger_error = trigger_error
        self._probe_error = probe_error
        self.events: list[tuple[object, ...]] = []
        self.mouse = _FakeMouse(self.events, click_error)
        self.state_calls = 0
        self.solve_calls: list[object] = []
        self.trigger_calls: list[object] = []
        self.token_calls: list[object] = []
        self.scripts: list[str] = []

    async def evaluate(self, script: str, arg: object = None) -> object:
        self.scripts.append(script)
        if "cap-state" in script:
            self.state_calls += 1
            self.events.append(("state", self.state_calls))
            if self._probe_error is not None:
                raise self._probe_error
            return _step(self._states, self.state_calls - 1)
        if "cap-solve" in script:
            self.solve_calls.append(arg)
            self.events.append(("solve", arg))
            if self._solve_error is not None:
                raise self._solve_error
            return self._solve_result
        if "cap-trigger" in script:
            self.trigger_calls.append(arg)
            self.events.append(("trigger", arg))
            if self._trigger_error is not None:
                raise self._trigger_error
            return self._trigger_result
        if "cap-token" in script:
            self.token_calls.append(arg)
            self.events.append(("token", arg))
            return _step(self._tokens, len(self.token_calls) - 1)
        raise AssertionError(f"unexpected evaluate script: {script!r}")

    def __getattr__(self, name: str) -> object:
        if name.startswith("__"):
            raise AttributeError(name)
        raise AssertionError(f"求解器不应访问 page.{name}")


# ---------------------------------------------------------------- solve() 路径


def test_solve_method_is_called_once_and_no_click_happens():
    page = _FakePage(
        [
            _state(_widget(can_solve=True)),
            _state(_widget(token="tok", can_solve=True)),
        ],
        tokens=["tok"],
    )

    assert run(solve_cap(page, Budget(500), poll_ms=1, discover_ms=30)) == "ok"

    assert page.solve_calls == [0]
    assert page.trigger_calls == []
    assert page.mouse.clicks == []


def test_solve_script_is_fire_and_forget_and_swallows_rejections():
    """``cap.ts:51-53``：``void widget.solve().catch(() => {})``。"""
    page = _FakePage([_state(_widget(can_solve=True))])

    assert run(solve_cap(page, Budget(30), poll_ms=1, discover_ms=30)) == "timeout"

    script = cap_solver._SOLVE_JS
    assert "solve()" in script
    assert ".catch" in script


# ---------------------------------------------------------------- 点击路径


def test_trigger_click_receives_the_shadow_center_coordinates():
    page = _FakePage(
        [
            _state(_widget(trigger=True)),
            _state(_widget(token="tok", trigger=True)),
        ],
        tokens=["tok"],
        trigger_result={"x": 150.5, "y": 220.25},
    )

    assert run(solve_cap(page, Budget(500), poll_ms=1, discover_ms=30)) == "ok"

    assert page.solve_calls == []
    assert page.trigger_calls == [0]
    assert page.mouse.clicks == [(150.5, 220.25)]


def test_trigger_script_scrolls_into_view_and_computes_the_center():
    """``cap.ts:58-61``：先 ``scrollIntoView``，再取 box 中心。"""
    script = cap_solver._TRIGGER_JS

    assert "scrollIntoView" in script
    assert "getBoundingClientRect" in script
    assert "box.width / 2" in script
    assert "box.height / 2" in script


def test_disabled_trigger_is_captcha_required_without_clicking():
    page = _FakePage([_state(_widget(trigger=True, disabled=True))])

    assert run(solve_cap(page, Budget(5000), poll_ms=1, discover_ms=30)) == "captcha-required"

    assert page.state_calls == 1
    assert page.trigger_calls == []
    assert page.mouse.clicks == []


def test_trigger_that_returns_no_box_is_captcha_required():
    """``cap.ts:59-62``：trigger 存在但 box 为 0 时源返回 false，不点。"""
    page = _FakePage([_state(_widget(trigger=True))], trigger_result=None)

    assert run(solve_cap(page, Budget(5000), poll_ms=1, discover_ms=30)) == "captcha-required"

    assert page.mouse.clicks == []


def test_mouse_click_failure_does_not_crash():
    page = _FakePage(
        [_state(_widget(trigger=True))],
        click_error=RuntimeError("Target page, context or browser has been closed"),
    )

    assert run(solve_cap(page, Budget(5000), poll_ms=1, discover_ms=30)) == "captcha-required"

    assert page.mouse.clicks == []


# ---------------------------------------------------------------- 发现窗口


def test_widget_mounted_later_is_still_driven():
    """``cap.ts:4-22``：widget 异步挂上时，先等窗口，再触发。"""
    page = _FakePage(
        [
            NO_WIDGET,
            NO_WIDGET,
            _state(_widget(can_solve=True)),
            _state(_widget(token="tok", can_solve=True)),
        ],
        tokens=["tok"],
    )

    assert run(solve_cap(page, Budget(500), poll_ms=1, discover_ms=30)) == "ok"

    assert page.state_calls == 3
    assert page.solve_calls == [0]


def test_no_widget_is_captcha_required_fast():
    page = _FakePage([NO_WIDGET])
    budget = Budget(5000)
    started = time.monotonic()

    assert run(solve_cap(page, budget, poll_ms=1, discover_ms=30)) == "captcha-required"

    assert page.state_calls > 1  # 确实等了一整个窗口，而不是单次探针
    assert page.solve_calls == []
    assert time.monotonic() - started < 0.5
    assert budget.remaining() > 4000


def test_visible_widget_without_any_entry_is_captcha_required_after_the_window():
    """没有 ``solve()``、没有 trigger、也没有 token：窗口用完就交回人工。"""
    page = _FakePage([_state(_widget())])
    budget = Budget(5000)

    assert run(solve_cap(page, budget, poll_ms=1, discover_ms=30)) == "captcha-required"

    assert page.state_calls > 1
    assert page.trigger_calls == []
    assert budget.remaining() > 4000


def test_discovery_is_capped_by_a_smaller_budget():
    """预算小于 3s 窗口时，等待被预算截断，绝不超预算。"""
    page = _FakePage([NO_WIDGET])
    budget = Budget(60)
    started = time.monotonic()

    assert run(solve_cap(page, budget, poll_ms=5, discover_ms=3000)) == "timeout"

    assert time.monotonic() - started < 0.5
    assert budget.remaining() == 0
    assert page.state_calls > 1


# ---------------------------------------------------------------- 预算


def test_budget_exhausted_while_waiting_for_the_token_is_timeout():
    page = _FakePage([_state(_widget(can_solve=True))])

    assert run(solve_cap(page, Budget(40), poll_ms=1, discover_ms=3000)) == "timeout"

    assert page.solve_calls == [0]  # 源不重试
    assert len(page.token_calls) > 1  # 一直在轮询同一个 widget
    assert set(page.token_calls) == {0}


def test_expired_budget_is_timeout_without_touching_the_page():
    page = _FakePage([_state(_widget(token="tok"))])

    assert run(solve_cap(page, Budget(0), poll_ms=1, discover_ms=30)) == "timeout"

    assert page.state_calls == 0
    assert page.solve_calls == []
    assert page.mouse.clicks == []


# ---------------------------------------------------------------- 已解状态与串行


def test_widgets_that_already_have_tokens_are_ok_without_driving():
    page = _FakePage([_state(_widget(token="tok"), _widget(1, token="tok"))])

    assert run(solve_cap(page, Budget(500), poll_ms=1, discover_ms=30)) == "ok"

    assert page.state_calls == 1
    assert page.solve_calls == []
    assert page.trigger_calls == []
    assert page.mouse.clicks == []


def test_multiple_widgets_are_solved_serially():
    """``cap.ts:68-84``：一次只驱动一个 widget，拿到 token 后才处理下一个。"""
    page = _FakePage(
        [
            _state(_widget(0, can_solve=True), _widget(1, can_solve=True)),
            _state(_widget(0, token="tok-0", can_solve=True), _widget(1, can_solve=True)),
        ],
        tokens=["tok-0", "tok-1"],
    )

    assert run(solve_cap(page, Budget(500), poll_ms=1, discover_ms=30)) == "ok"

    assert page.solve_calls == [0, 1]
    assert page.events == [
        ("state", 1),
        ("solve", 0),
        ("token", 0),
        ("state", 2),
        ("solve", 1),
        ("token", 1),
    ]


# ---------------------------------------------------------------- token 轮询


def test_token_is_read_even_when_the_widget_becomes_invisible_after_driving():
    """``cap.ts:70-80``：token 轮询按裸 index 取 widget，不做可见性过滤。

    驱动之后 widget 可能因重排/隐藏而短暂从可见快照里消失（宽高归 0 或
    ``visibility: hidden``）；此时它仍可能已经持有 token，必须读到并返回 ``ok``。
    """
    page = _FakePage(
        [
            _state(_widget(can_solve=True)),
            NO_WIDGET,  # 驱动后不可见：可见快照为空，但 token 已经由 widget 填入
        ],
        tokens=["captcha-token"],
    )

    assert run(solve_cap(page, Budget(100), poll_ms=1, discover_ms=30)) == "ok"

    assert page.token_calls == [0]
    assert page.state_calls == 1


@pytest.mark.parametrize("token", ["abcde", "abcdefghijkl"])
def test_token_criterion_is_non_empty_not_a_length_threshold(token: str):
    """``cap.ts:46-47``、``:78-79``：token 只要非空就成功（5 与 12 字符都行）。"""
    page = _FakePage(
        [
            _state(_widget(can_solve=True)),
            _state(_widget(token=token, can_solve=True)),
        ],
        tokens=[token],
    )

    assert run(solve_cap(page, Budget(500), poll_ms=1, discover_ms=30)) == "ok"

    assert page.token_calls == [0]


# ---------------------------------------------------------------- 异常降级


def test_probe_failure_is_treated_as_no_widget():
    page = _FakePage([NO_WIDGET], probe_error=RuntimeError("navigation in progress"))

    assert run(solve_cap(page, Budget(5000), poll_ms=1, discover_ms=30)) == "captcha-required"

    assert page.state_calls > 1
    assert page.solve_calls == []


def test_solve_evaluate_failure_does_not_crash():
    page = _FakePage(
        [_state(_widget(can_solve=True))],
        solve_error=RuntimeError("execution context was destroyed"),
    )

    assert run(solve_cap(page, Budget(5000), poll_ms=1, discover_ms=30)) == "captcha-required"

    assert page.solve_calls == [0]
    assert page.mouse.clicks == []


def test_trigger_evaluate_failure_does_not_crash():
    page = _FakePage(
        [_state(_widget(trigger=True))],
        trigger_error=RuntimeError("execution context was destroyed"),
    )

    assert run(solve_cap(page, Budget(5000), poll_ms=1, discover_ms=30)) == "captcha-required"

    assert page.trigger_calls == [0]
    assert page.mouse.clicks == []


# ---------------------------------------------------------------- 脚本契约


def test_state_script_matches_the_source_selectors_and_field_names():
    """``cap.ts:36-48``：可见性、字段名与 token 来源都要与源一致。"""
    script = cap_solver._STATE_JS

    assert 'document.querySelectorAll("cap-widget")' in script
    assert "getBoundingClientRect" in script
    assert "visibility" in script
    assert "data-cap-hidden-field-name" in script
    assert '"cap-token"' in script
    assert "tokenValue" in script
    assert "input[type='hidden']" in script
    assert ".captcha-trigger, [part=trigger]" in script


def test_token_script_reads_the_raw_index_without_a_visibility_filter():
    """``cap.ts:70-80``：token 轮询直接按下标取元素，不读可见性、不算 box。"""
    script = cap_solver._TOKEN_JS

    assert 'document.querySelectorAll("cap-widget")[index]' in script
    assert "visibility" not in script
    assert "getBoundingClientRect" not in script
    assert "data-cap-hidden-field-name" in script
    assert '"cap-token"' in script
    assert "tokenValue" in script


def test_page_world_probes_are_prefixed_but_the_trigger_is_not():
    """``tokenValue``/``solve()`` 在页面世界；trigger 只是 open shadow root 里的 DOM。"""
    page = _FakePage(
        [
            _state(_widget(can_solve=True)),
            _state(_widget(token="tok", can_solve=True)),
        ],
        tokens=["tok"],
    )
    assert run(solve_cap(page, Budget(500), poll_ms=1, discover_ms=30)) == "ok"

    state_script = next(item for item in page.scripts if "cap-state" in item)
    solve_script = next(item for item in page.scripts if "cap-solve" in item)
    token_script = next(item for item in page.scripts if "cap-token" in item)
    assert state_script.startswith("mw:")
    assert solve_script.startswith("mw:")
    assert token_script.startswith("mw:")


def test_trigger_probe_stays_in_the_isolated_world():
    """trigger 只读 DOM 与 open shadow root，隔离世界就能读，不该加 ``mw:``。"""
    page = _FakePage(
        [
            _state(_widget(trigger=True)),
            _state(_widget(token="tok", trigger=True)),
        ],
        tokens=["tok"],
    )
    assert run(solve_cap(page, Budget(500), poll_ms=1, discover_ms=30)) == "ok"

    trigger_script = next(item for item in page.scripts if "cap-trigger" in item)
    assert not trigger_script.startswith("mw:")
