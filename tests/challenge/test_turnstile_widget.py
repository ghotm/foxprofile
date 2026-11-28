"""Turnstile 独立 widget 等待器的离线测试。

全部用 fake page：``evaluate`` 按脚本内容分流成两个探针（DOM 里的
``cf-turnstile-response`` 与 ``turnstile.getResponse()``），各自按调用次数取值，
取完后停在最后一帧。fake 只实现 ``evaluate``——等待器若偷偷读 title/content/frames
（即误用 Cloudflare 间歇页逻辑）会直接 AttributeError。

预算给得很小、``poll_ms=1``，测试不 sleep 真实时间。
"""

from __future__ import annotations

import asyncio
from typing import Any

from src.services.challenge.budget import Budget
from src.services.challenge.waiters import wait_turnstile_widget
from tests.challenge.fixtures.cloudflare import CF_TURNSTILE_MARKUP

LONG_TOKEN = "0.abcdefghijklmnop"  # 远长于 10
TEN_CHARS = "0123456789"  # 恰好 10 个字符：仍不算通过
TURNSTILE_HTML = CF_TURNSTILE_MARKUP[0]
CLEAN_HTML = (
    "<html><head><title>Done</title></head>"
    "<body>You bypassed the Cloudflare challenge!</body></html>"
)


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def _step(steps: list[Any], index: int) -> Any:
    return steps[min(index, len(steps) - 1)]


class _FakePage:
    """只实现 ``evaluate``；两个探针按 JS 内容区分。"""

    def __init__(
        self,
        *,
        token: str | list[str] = "",
        present: bool | list[bool] = False,
        api: str | Exception | list[str | Exception] = "",
        content: str | list[str] = "",
        aria_checked: bool = False,
        dom_error: Exception | None = None,
        clock: _Clock | None = None,
        step_seconds: float = 0.025,
    ) -> None:
        self._token_steps = token if isinstance(token, list) else [token]
        self._present_steps = present if isinstance(present, list) else [present]
        self._api_steps = api if isinstance(api, list) else [api]
        self._content_steps = content if isinstance(content, list) else [content]
        self.aria_checked = aria_checked
        self.dom_error = dom_error
        self.clock = clock
        self.step_seconds = step_seconds
        self.dom_calls = 0
        self.api_calls = 0
        self.content_calls = 0
        self._content_index = 0
        self.scripts: list[str] = []

    async def content(self) -> str:
        self.content_calls += 1
        value = _step(self._content_steps, self._content_index)
        self._content_index += 1
        return value

    async def evaluate(self, script: str) -> object:
        # 注入 fake clock 时，每次探针推进一点时间，让轮询节奏可确定性复现。
        # ``_Clock`` 的单位是秒（Budget 内部乘 1000 换成毫秒）。
        if self.clock is not None:
            self.clock.now += self.step_seconds
        self.scripts.append(script)
        if "cf-turnstile-response" in script:
            self.dom_calls += 1
            if self.dom_error is not None:
                raise self.dom_error
            index = self.dom_calls - 1
            return {
                "present": _step(self._present_steps, index),
                "value": _step(self._token_steps, index),
                # 勾选态只是"点上了"，本等待器不应据此判成功。
                "ariaChecked": self.aria_checked,
            }
        if "getResponse" in script:
            self.api_calls += 1
            value = _step(self._api_steps, self.api_calls - 1)
            if isinstance(value, Exception):
                raise value
            return value
        raise AssertionError(f"unexpected evaluate script: {script!r}")


class _Clicker:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.calls = 0
        self.error = error

    async def __call__(self) -> object:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return "b"  # 段名只表示"点了一下"，不表示通过


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


# ---------------------------------------------------------------- 判据 ①：隐藏输入


def test_token_in_the_hidden_input_is_ok():
    page = _FakePage(token=LONG_TOKEN, present=True)
    assert run(wait_turnstile_widget(page, Budget(500), poll_ms=1)) == "ok"
    assert page.dom_calls == 1
    assert page.api_calls == 0


def test_token_must_be_longer_than_ten_characters():
    page = _FakePage(token=TEN_CHARS, present=True)
    assert run(wait_turnstile_widget(page, Budget(30), poll_ms=1)) == "timeout"


def test_token_appearing_on_a_later_poll_is_ok():
    page = _FakePage(token=["", LONG_TOKEN], present=True)
    assert run(wait_turnstile_widget(page, Budget(500), poll_ms=1)) == "ok"
    assert page.dom_calls == 2


# ---------------------------------------------------------------- 判据 ②：turnstile API


def test_turnstile_api_response_is_ok_when_the_input_is_absent():
    # widget 在 iframe/shadow 里时主文档可能没有隐藏输入，只能问 API。
    page = _FakePage(present=False, api=LONG_TOKEN)
    assert run(wait_turnstile_widget(page, Budget(500), poll_ms=1)) == "ok"


def test_turnstile_api_errors_are_treated_as_no_token():
    page = _FakePage(api=RuntimeError("turnstile is not defined"))
    assert run(wait_turnstile_widget(page, Budget(30), poll_ms=1)) == "timeout"


def test_only_the_api_probe_runs_in_the_page_main_world():
    """``getResponse()`` 在页面世界；隐藏输入只是 DOM，隔离世界就能读。"""
    page = _FakePage(present=False, api=LONG_TOKEN)
    assert run(wait_turnstile_widget(page, Budget(500), poll_ms=1)) == "ok"

    dom_script = next(item for item in page.scripts if "cf-turnstile-response" in item)
    api_script = next(item for item in page.scripts if "getResponse" in item)
    assert not dom_script.startswith("mw:")
    assert api_script.startswith("mw:")


# ---------------------------------------------------------------- 判据 ③：节点被消费


def test_removed_token_node_counts_as_a_consumed_token():
    # 首轮节点在、值仍是空；下一轮节点已被页面回调消费掉（连值一起消失）。
    page = _FakePage(token="", present=[True, False])
    assert run(wait_turnstile_widget(page, Budget(500), poll_ms=1)) == "ok"
    assert page.dom_calls == 2


def test_token_node_missing_from_the_start_is_never_consumed():
    page = _FakePage(token="", present=False)
    assert run(wait_turnstile_widget(page, Budget(30), poll_ms=1)) == "timeout"
    assert page.dom_calls > 1


# ---------------------------------------------------------------- 判据 ④：widget 自行消失


def test_widget_that_disappears_with_a_clean_page_is_ok():
    """widget 曾存在、随后整页被换成正常内容：挑战已自行放行。"""
    page = _FakePage(present=False, content=[TURNSTILE_HTML, CLEAN_HTML])
    assert run(wait_turnstile_widget(page, Budget(500), poll_ms=1)) == "ok"
    assert page.dom_calls == 2
    assert page.content_calls == 2


def test_widget_that_stays_on_the_page_is_not_ok():
    """widget 一直在、页面仍命中 turnstile：不能因为读不到 token 就判通过。"""
    page = _FakePage(present=False, content=TURNSTILE_HTML)
    assert run(wait_turnstile_widget(page, Budget(30), poll_ms=1)) == "timeout"
    assert page.content_calls > 1


def test_no_widget_from_the_start_never_counts_as_success():
    """首次观测就没有 widget：保持原语义，按超时/点击用尽处理。"""
    page = _FakePage(present=False, content=CLEAN_HTML)
    assert run(wait_turnstile_widget(page, Budget(30), poll_ms=1)) == "timeout"
    assert page.content_calls == 1


def test_no_widget_from_the_start_with_clicks_is_captcha_required():
    page = _FakePage(present=False, content=CLEAN_HTML)
    clicker = _Clicker()
    result = run(
        wait_turnstile_widget(
            page,
            Budget(5000),
            click=clicker,
            click_interval_ms=1,
            max_clicks=2,
            poll_ms=1,
        )
    )
    assert result == "captcha-required"
    assert clicker.calls == 2


# ---------------------------------------------------------------- 勾选态不算成功


def test_checked_checkbox_without_a_token_keeps_polling():
    page = _FakePage(token="", present=True, aria_checked=True)
    assert run(wait_turnstile_widget(page, Budget(30), poll_ms=1)) == "timeout"
    assert page.dom_calls > 1


# ---------------------------------------------------------------- 点击节奏与上限


def test_clicks_stop_at_max_clicks_without_a_token():
    page = _FakePage()
    clicker = _Clicker()
    result = run(
        wait_turnstile_widget(
            page,
            Budget(5000),
            click=clicker,
            click_interval_ms=1,
            max_clicks=3,
            poll_ms=1,
        )
    )
    assert result == "captcha-required"
    assert clicker.calls == 3


def test_click_return_value_does_not_count_as_success():
    page = _FakePage()
    clicker = _Clicker()
    result = run(
        wait_turnstile_widget(
            page,
            Budget(5000),
            click=clicker,
            click_interval_ms=1,
            poll_ms=1,
        )
    )
    assert result == "captcha-required"
    assert clicker.calls == 3


def test_click_exception_does_not_break_the_waiter():
    page = _FakePage()
    clicker = _Clicker(error=RuntimeError("frame detached"))
    result = run(
        wait_turnstile_widget(
            page,
            Budget(5000),
            click=clicker,
            click_interval_ms=1,
            max_clicks=2,
            poll_ms=1,
        )
    )
    assert result == "captcha-required"
    assert clicker.calls == 2


def test_token_after_a_click_is_ok():
    page = _FakePage(token=["", LONG_TOKEN], present=True)
    clicker = _Clicker()
    result = run(
        wait_turnstile_widget(
            page,
            Budget(500),
            click=clicker,
            click_interval_ms=1,
            poll_ms=1,
        )
    )
    assert result == "ok"
    assert clicker.calls == 1


# ---------------------------------------------------------------- 预算


def test_exhausted_budget_is_timeout_without_touching_the_page():
    page = _FakePage()
    clicker = _Clicker()
    assert run(wait_turnstile_widget(page, Budget(0), click=clicker, poll_ms=1)) == "timeout"
    assert clicker.calls == 0
    assert page.dom_calls == 0


def test_click_none_only_observes_and_times_out():
    page = _FakePage()
    assert run(wait_turnstile_widget(page, Budget(30), poll_ms=1)) == "timeout"
    assert page.dom_calls > 1
    assert page.api_calls > 1


def test_no_click_when_the_remaining_budget_is_below_one_interval():
    """``turnstile.ts:33``：``deadline - now > 2000``，剩余不足一个间隔就只观察。

    预算 1.5 个点击间隔：首轮点 1 次，下一次点击机会要等到一整个间隔之后，此时
    只剩 0.5 个间隔，守卫应拒绝第二次点击。
    """
    clock = _Clock()
    page = _FakePage(clock=clock)
    clicker = _Clicker()

    result = run(
        wait_turnstile_widget(
            page,
            Budget(300, clock=clock),
            click=clicker,
            click_interval_ms=200,
            poll_ms=1,
        )
    )

    assert result == "timeout"
    assert clicker.calls == 1


def test_exhausted_clicks_win_over_an_expired_budget():
    # 第一次点击就把预算耗光：点击已用尽，结果应是 captcha-required 而非 timeout。
    clock = _Clock()
    clicks = 0

    async def clicking() -> object:
        nonlocal clicks
        clicks += 1
        clock.now += 1.0
        return None

    page = _FakePage()
    result = run(
        wait_turnstile_widget(
            page,
            Budget(1000, clock=clock),
            click=clicking,
            click_interval_ms=0,
            max_clicks=1,
            poll_ms=1,
        )
    )
    assert result == "captcha-required"
    assert clicks == 1


# ---------------------------------------------------------------- 导航中读不到 DOM


def test_dom_probe_failure_does_not_raise():
    page = _FakePage(dom_error=RuntimeError("execution context was destroyed"))
    assert run(wait_turnstile_widget(page, Budget(30), poll_ms=1)) == "timeout"
    assert page.dom_calls > 1
