"""ALTCHA widget 求解器的离线测试。

fake page 只实现 ``evaluate``；未知属性访问直接抛 ``AssertionError``，因此实现若
偷偷用 ``content``/``locator``/``frames``（即偏离"只调 verify()"的契约）会立刻失败。
``evaluate`` 按脚本里的注释标记分流成两个探针：状态探针与 ``verify()`` 触发。

金标来源：``trawl/packages/tiers/src/solvers/altcha.ts``

* ``:6-17`` 成功判据（隐藏 input 长度 > 20，或 widget state 为 ``verified``）；
* ``:19-34``、``:44`` 有界等待 widget 挂载（最多 5s、250ms 一次）；
* ``:47-58`` 只调一次 ``verify()``，不点表单控件。
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from src.services.challenge.budget import Budget
from src.services.challenge.solvers import altcha as altcha_solver
from src.services.challenge.solvers import solve_altcha


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def _step(steps: list[Any], index: int) -> Any:
    return steps[min(index, len(steps) - 1)]


def _state(
    *,
    present: bool = True,
    verified: bool = False,
    can_verify: bool | None = None,
) -> dict[str, object]:
    # 没有元素就没有方法：present=False 时 canVerify 必为 False（与真实探针一致）。
    if can_verify is None:
        can_verify = present
    return {"present": present, "verified": verified, "canVerify": can_verify}


@pytest.fixture(autouse=True)
def _short_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    """把"等 widget 挂载"的窗口压到 30ms（真实值是源里的 5s，测试里不值得真等）。"""
    monkeypatch.setattr(altcha_solver, "_DISCOVERY_MS", 30)


class _FakePage:
    """只有 ``evaluate``；探针结果按调用次数取值，取完后停在最后一帧。"""

    def __init__(
        self,
        probes: dict[str, object] | list[dict[str, object]],
        *,
        verify: object = True,
        probe_error: Exception | None = None,
        verify_error: Exception | None = None,
    ) -> None:
        self._probes = probes if isinstance(probes, list) else [probes]
        self._verify = verify
        self._probe_error = probe_error
        self._verify_error = verify_error
        self.probe_calls = 0
        self.verify_calls = 0
        self.scripts: list[str] = []

    async def evaluate(self, script: str) -> object:
        self.scripts.append(script)
        if "altcha-verify" in script:
            self.verify_calls += 1
            if self._verify_error is not None:
                raise self._verify_error
            return self._verify
        if "altcha-state" in script:
            self.probe_calls += 1
            if self._probe_error is not None:
                raise self._probe_error
            return _step(self._probes, self.probe_calls - 1)
        raise AssertionError(f"unexpected evaluate script: {script!r}")

    def __getattr__(self, name: str) -> object:
        if name.startswith("__"):
            raise AttributeError(name)
        raise AssertionError(f"求解器不应访问 page.{name}")


# ---------------------------------------------------------------- 成功判据


def test_verified_widget_state_is_ok_without_calling_verify():
    page = _FakePage(_state(verified=True))
    assert run(solve_altcha(page, Budget(500), poll_ms=1)) == "ok"
    assert page.probe_calls == 1
    assert page.verify_calls == 0


def test_probe_checks_the_hidden_input_and_the_widget_state():
    """判据必须与 ``altcha.ts:9-14`` 一致：input > 20 或 state == verified。"""
    page = _FakePage(_state(verified=True))
    assert run(solve_altcha(page, Budget(500), poll_ms=1)) == "ok"
    script = page.scripts[0]
    assert 'input[name^="altcha"]' in script  # 源里的精确选择器是 input[name="altcha"]
    assert "length > 20" in script
    assert '"verified"' in script
    assert "getState" in script


def test_both_probes_run_in_the_page_main_world():
    """``getState()``/``verify()`` 只在页面世界可见，两个探针都必须带 ``mw:``。"""
    page = _FakePage([_state(), _state(verified=True)])
    assert run(solve_altcha(page, Budget(500), poll_ms=1)) == "ok"

    assert page.scripts[0].startswith("mw:")
    verify_script = next(item for item in page.scripts if "altcha-verify" in item)
    assert verify_script.startswith("mw:")


def test_verify_is_invoked_exactly_once_and_polling_reaches_ok():
    page = _FakePage([_state(), _state(), _state(verified=True)])
    assert run(solve_altcha(page, Budget(500), poll_ms=1)) == "ok"
    assert page.verify_calls == 1
    # 发现阶段一次（verify 已就绪），触发后每轮一次，直到 verified。
    assert page.probe_calls == 3


# ---------------------------------------------------------------- 发现窗口


def test_widget_mounted_later_is_still_driven():
    """``altcha.ts:44``：widget 异步挂上时，先等它，再调 verify()。"""
    page = _FakePage(
        [
            _state(present=False),
            _state(present=False),
            _state(),
            _state(verified=True),
        ]
    )
    assert run(solve_altcha(page, Budget(500), poll_ms=1)) == "ok"
    assert page.verify_calls == 1
    assert page.probe_calls == 4


def test_widget_that_never_mounts_is_captcha_required_fast():
    page = _FakePage(_state(present=False))
    budget = Budget(5000)
    started = time.monotonic()

    assert run(solve_altcha(page, budget, poll_ms=1)) == "captcha-required"

    assert page.probe_calls > 1  # 确实等了一整个窗口，而不是单次探针
    assert page.verify_calls == 0
    assert time.monotonic() - started < 0.5
    assert budget.remaining() > 4000


def test_discovery_is_capped_by_a_smaller_budget(monkeypatch: pytest.MonkeyPatch):
    """预算小于源的 5s 窗口时，等待被预算截断，绝不超预算。"""
    monkeypatch.setattr(altcha_solver, "_DISCOVERY_MS", 5000)
    page = _FakePage(_state(present=False))
    budget = Budget(60)
    started = time.monotonic()

    assert run(solve_altcha(page, budget, poll_ms=5)) == "timeout"

    elapsed = time.monotonic() - started
    assert elapsed < 0.5
    assert budget.remaining() == 0
    assert page.verify_calls == 0


# ---------------------------------------------------------------- 降级路径


def test_absent_widget_is_captcha_required_without_burning_the_budget():
    page = _FakePage(_state(present=False))
    budget = Budget(5000)
    assert run(solve_altcha(page, budget, poll_ms=1)) == "captcha-required"
    assert page.probe_calls > 1
    assert page.verify_calls == 0
    assert budget.remaining() > 4000


def test_widget_without_a_verify_entry_is_captcha_required():
    page = _FakePage(_state(can_verify=False))
    budget = Budget(5000)
    assert run(solve_altcha(page, budget, poll_ms=1)) == "captcha-required"
    assert page.verify_calls == 0
    assert budget.remaining() > 4000


def test_verify_that_throws_synchronously_does_not_crash():
    # 页面脚本里 verify() 自己抛错时，evaluate 返回 False；实现不得重试或抛出。
    page = _FakePage(_state(), verify=False)
    assert run(solve_altcha(page, Budget(5000), poll_ms=1)) == "captcha-required"
    assert page.verify_calls == 1


def test_verify_that_raises_at_the_evaluate_level_is_quietly_degraded():
    page = _FakePage(_state(), verify_error=RuntimeError("execution context was destroyed"))
    assert run(solve_altcha(page, Budget(5000), poll_ms=1)) == "captcha-required"
    assert page.verify_calls == 1


def test_probe_failure_is_treated_as_no_widget():
    page = _FakePage(_state(), probe_error=RuntimeError("navigation in progress"))
    assert run(solve_altcha(page, Budget(5000), poll_ms=1)) == "captcha-required"
    assert page.verify_calls == 0


# ---------------------------------------------------------------- 预算


def test_budget_exhausted_without_verification_is_timeout():
    page = _FakePage(_state())
    assert run(solve_altcha(page, Budget(30), poll_ms=1)) == "timeout"
    assert page.probe_calls > 1
    assert page.verify_calls == 1


def test_expired_budget_is_timeout_without_touching_the_page():
    page = _FakePage(_state(verified=True))
    assert run(solve_altcha(page, Budget(0), poll_ms=1)) == "timeout"
    assert page.probe_calls == 0
    assert page.verify_calls == 0


# ---------------------------------------------------------------- 脚本契约


def test_verify_script_is_fire_and_forget_and_swallows_rejections():
    """``altcha.ts:47-58``：``void widget.verify().catch(() => {})``。"""
    page = _FakePage(_state(), verify=True)
    assert run(solve_altcha(page, Budget(30), poll_ms=1)) == "timeout"
    script = next(item for item in page.scripts if "altcha-verify" in item)
    assert "verify()" in script
    assert ".catch" in script
