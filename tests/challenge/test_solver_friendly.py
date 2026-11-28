"""Friendly Captcha widget 求解器的离线测试。

fake page 只实现 ``evaluate`` 与 ``locator``（``content`` 也允许，但实现用不到）；
未知属性访问直接抛 ``AssertionError``，因此实现若试图写 DOM（``fill``/``evaluate``
里赋值 ``input.value``）会立刻暴露：fake 没有任何写入口。

金标来源：``trawl/packages/tiers/src/solvers/friendlyCaptcha.ts``

* ``:5-6`` 选择器：``.frc-captcha`` 与 ``input[name="frc-captcha-solution"],
  input[name="frc-captcha-response"]``；
* ``:10-29`` 成功判据：input 值 > 20 且不以 ``.`` 开头，或 ``frcWidget.getState()
  === "completed"`` 且 response 合格；
* ``:31-52``、``:62`` 有界等待 widget 挂载（最多 3s、250ms 一次）；
* ``:65-84`` v2 只调一次 ``frcWidget.start()``；
* ``:100-110`` v1 只点 ``.frc-captcha .frc-button``，**从不写回 input**；
* ``friendlyCaptchaPow.ts:72-79`` 本地解的提交形态
  ``signature.puzzleB64.solutionsB64.diagnosticsB64``。
"""

from __future__ import annotations

import asyncio
import base64
import math
import threading
import time
from dataclasses import dataclass
from typing import Any

import pytest

from src.services.challenge.budget import Budget
from src.services.challenge.solvers import friendly as friendly_solver
from src.services.challenge.solvers import solve_friendly
from src.services.challenge.solvers.friendly import build_friendly_response

SIGNATURE = "server-signature"
# ``fixtures/friendlyCaptcha.ts:4-10``：32 字节 puzzle，[12]=1、[14]=2、[15]=1。
PUZZLE = bytes([0] * 12 + [1, 0, 2, 1] + [0] * 16)
PUZZLE_ATTR = f"{SIGNATURE}.{base64.b64encode(PUZZLE).decode()}"


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def _step(steps: list[Any], index: int) -> Any:
    return steps[min(index, len(steps) - 1)]


def _state(
    *,
    present: bool = True,
    verified: bool = False,
    can_start: bool = False,
    legacy: bool = False,
    puzzle: str = "",
) -> dict[str, object]:
    return {
        "present": present,
        "verified": verified,
        "canStart": can_start,
        "hasLegacyControl": legacy,
        "puzzle": puzzle,
    }


@pytest.fixture(autouse=True)
def _short_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    """把"等 widget 挂载"的窗口压到 30ms（真实值是源里的 3s，测试里不值得真等）。"""
    monkeypatch.setattr(friendly_solver, "_DISCOVERY_MS", 30)


@dataclass
class _Click:
    selector: str
    timeout: int | None
    force: bool


class _Locator:
    def __init__(self, page: _FakePage, selector: str) -> None:
        self._page = page
        self._selector = selector

    @property
    def first(self) -> _Locator:
        return self

    async def click(self, *, timeout: int | None = None, force: bool = False) -> None:
        # 先记录再抛错：点击"尝试过"本身就是被测行为。
        self._page.clicks.append(_Click(self._selector, timeout, force))
        if self._page.click_error is not None:
            raise self._page.click_error


class _FakePage:
    """``evaluate`` 按标记分流；``locator`` 只提供 ``.first.click()``。"""

    def __init__(
        self,
        probes: dict[str, object] | list[dict[str, object]],
        *,
        start: object = True,
        probe_error: Exception | None = None,
        start_error: Exception | None = None,
        click_error: Exception | None = None,
    ) -> None:
        self._probes = probes if isinstance(probes, list) else [probes]
        self._start = start
        self._probe_error = probe_error
        self._start_error = start_error
        self.click_error = click_error
        self.probe_calls = 0
        self.start_calls = 0
        self.clicks: list[_Click] = []
        self.scripts: list[str] = []

    async def evaluate(self, script: str) -> object:
        self.scripts.append(script)
        if "friendly-start" in script:
            self.start_calls += 1
            if self._start_error is not None:
                raise self._start_error
            return self._start
        if "friendly-state" in script:
            self.probe_calls += 1
            if self._probe_error is not None:
                raise self._probe_error
            return _step(self._probes, self.probe_calls - 1)
        raise AssertionError(f"unexpected evaluate script: {script!r}")

    def locator(self, selector: str) -> _Locator:
        return _Locator(self, selector)

    def __getattr__(self, name: str) -> object:
        if name.startswith("__"):
            raise AttributeError(name)
        raise AssertionError(f"求解器不应访问 page.{name}")


class _LocalSolve:
    """打桩 ``solve_friendly_v1``：记录线程，返回固定解。"""

    def __init__(self, result: bytes | None) -> None:
        self.result = result
        self.calls = 0
        self.threads: list[threading.Thread] = []
        self.puzzles: list[bytes] = []

    def __call__(self, puzzle: bytes, threads: int = 1, *, timeout_ms: int = 1000) -> bytes | None:
        self.calls += 1
        self.puzzles.append(puzzle)
        self.threads.append(threading.current_thread())
        return self.result


# ---------------------------------------------------------------- v2：start() + 轮询


def test_v2_start_is_called_once_and_the_token_is_ok():
    page = _FakePage(
        [
            _state(can_start=True),
            _state(can_start=True),
            _state(can_start=True, verified=True),
        ]
    )
    assert run(solve_friendly(page, Budget(500), poll_ms=1)) == "ok"
    assert page.start_calls == 1
    assert page.probe_calls == 3
    assert page.clicks == []


def test_already_completed_widget_is_ok_without_start():
    page = _FakePage(_state(can_start=True, verified=True))
    assert run(solve_friendly(page, Budget(500), poll_ms=1)) == "ok"
    assert page.start_calls == 0
    assert page.probe_calls == 1


def test_v2_that_never_completes_times_out_after_a_single_start():
    page = _FakePage(_state(can_start=True))
    assert run(solve_friendly(page, Budget(30), poll_ms=1)) == "timeout"
    assert page.start_calls == 1
    assert page.probe_calls > 1


def test_start_that_throws_does_not_crash_the_solver():
    page = _FakePage(_state(can_start=True), start_error=RuntimeError("widget detached"))
    assert run(solve_friendly(page, Budget(30), poll_ms=1)) == "timeout"
    assert page.start_calls == 1


# ---------------------------------------------------------------- 发现窗口


def test_v2_widget_mounted_later_is_still_started():
    """``friendlyCaptcha.ts:62``：widget 异步挂上时，先等 start() 就绪。"""
    page = _FakePage(
        [
            _state(present=False),
            _state(present=False),
            _state(can_start=True),
            _state(can_start=True, verified=True),
        ]
    )
    assert run(solve_friendly(page, Budget(500), poll_ms=1)) == "ok"
    assert page.start_calls == 1
    assert page.probe_calls == 4


def test_v1_legacy_control_mounted_later_is_clicked():
    page = _FakePage(
        [
            _state(present=False),
            _state(present=False),
            _state(legacy=True),
            _state(legacy=True, verified=True),
        ]
    )
    assert run(solve_friendly(page, Budget(500), poll_ms=1)) == "ok"
    assert [click.selector for click in page.clicks] == [".frc-captcha .frc-button"]
    assert page.probe_calls == 4


def test_widget_that_never_mounts_is_captcha_required_fast():
    page = _FakePage(_state(present=False))
    budget = Budget(5000)
    started = time.monotonic()

    assert run(solve_friendly(page, budget, poll_ms=1)) == "captcha-required"

    assert page.probe_calls > 1  # 确实等了一整个窗口，而不是单次探针
    assert page.start_calls == 0
    assert page.clicks == []
    assert time.monotonic() - started < 0.5
    assert budget.remaining() > 4000


def test_present_widget_without_any_entry_is_captcha_required():
    """窗口到期仍既无 ``start()`` 也无 legacy 控件：交回人工，不空转到 timeout。"""
    page = _FakePage(_state())
    budget = Budget(5000)
    started = time.monotonic()

    assert run(solve_friendly(page, budget, poll_ms=1)) == "captcha-required"

    assert page.probe_calls > 1
    assert page.start_calls == 0
    assert page.clicks == []
    assert time.monotonic() - started < 0.5
    assert budget.remaining() > 4000


def test_discovery_is_capped_by_a_smaller_budget(monkeypatch: pytest.MonkeyPatch):
    """预算小于源的 3s 窗口时，等待被预算截断，绝不超预算。"""
    monkeypatch.setattr(friendly_solver, "_DISCOVERY_MS", 3000)
    page = _FakePage(_state(present=False))
    budget = Budget(60)
    started = time.monotonic()

    assert run(solve_friendly(page, budget, poll_ms=5)) == "timeout"

    elapsed = time.monotonic() - started
    assert elapsed < 0.5
    assert budget.remaining() == 0
    assert page.start_calls == 0


# ---------------------------------------------------------------- v1：本地 PoW 降级


def test_v1_without_the_native_library_is_captcha_required(monkeypatch):
    local = _LocalSolve(None)
    monkeypatch.setattr(friendly_solver, "solve_friendly_v1", local)
    page = _FakePage(_state(legacy=True, puzzle=PUZZLE_ATTR))
    budget = Budget(5000)

    assert run(solve_friendly(page, budget, poll_ms=1)) == "captcha-required"
    assert local.calls == 1
    assert local.puzzles == [PUZZLE]
    # 缺库时不点控件、不耗预算。
    assert page.clicks == []
    assert budget.remaining() > 4000


def test_v1_local_solve_runs_off_the_event_loop(monkeypatch):
    local = _LocalSolve(bytes(16))
    monkeypatch.setattr(friendly_solver, "solve_friendly_v1", local)
    page = _FakePage(_state(legacy=True, puzzle=PUZZLE_ATTR))

    assert run(solve_friendly(page, Budget(120), poll_ms=1)) == "timeout"
    assert local.calls == 1
    assert local.threads[0] is not threading.main_thread()


def test_v1_local_solution_still_only_triggers_the_widget(monkeypatch):
    """有解也不写 DOM：源在 v1 只点 ``.frc-captcha .frc-button``（:100-110）。"""
    local = _LocalSolve(bytes(16))
    monkeypatch.setattr(friendly_solver, "solve_friendly_v1", local)
    page = _FakePage(
        [
            _state(legacy=True, puzzle=PUZZLE_ATTR),
            _state(legacy=True, puzzle=PUZZLE_ATTR, verified=True),
        ]
    )

    assert run(solve_friendly(page, Budget(500), poll_ms=1)) == "ok"
    assert local.calls == 1
    assert [click.selector for click in page.clicks] == [".frc-captcha .frc-button"]
    assert page.clicks[0].force is True


def test_v1_malformed_puzzle_falls_back_to_the_legacy_control(monkeypatch):
    local = _LocalSolve(bytes(16))
    monkeypatch.setattr(friendly_solver, "solve_friendly_v1", local)
    page = _FakePage(
        [
            _state(legacy=True, puzzle="not-a-puzzle"),
            _state(legacy=True, puzzle="not-a-puzzle", verified=True),
        ]
    )

    assert run(solve_friendly(page, Budget(500), poll_ms=1)) == "ok"
    assert local.calls == 0
    assert [click.selector for click in page.clicks] == [".frc-captcha .frc-button"]


def test_legacy_widget_without_a_puzzle_is_clicked_and_polled():
    page = _FakePage([_state(legacy=True), _state(legacy=True, verified=True)])
    assert run(solve_friendly(page, Budget(500), poll_ms=1)) == "ok"
    assert page.start_calls == 0
    assert [click.selector for click in page.clicks] == [".frc-captcha .frc-button"]


def test_legacy_click_failure_is_quietly_ignored():
    page = _FakePage(_state(legacy=True), click_error=RuntimeError("element is not attached"))
    assert run(solve_friendly(page, Budget(30), poll_ms=1)) == "timeout"
    assert len(page.clicks) == 1


# ---------------------------------------------------------------- 硬性条件：run_pow 不在事件循环里


def test_v1_local_pow_never_runs_on_the_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """``run_pow`` 换成"在事件循环线程就抛错"的探针，求解仍能走到 ok。

    这是接线层的硬性验收条件：``solve_friendly_v1`` 内部的 ``run_pow`` 是同步
    阻塞调用，必须在 executor 里执行；直接留在事件循环上会让整个 API 服务卡住
    最多约 3 秒。
    """
    import json

    from src.services.challenge.pow import friendly as pow_friendly

    calls: list[threading.Thread] = []
    # 解出来是 2 条 × 8 字节（``PUZZLE[14] == 2``）。
    solutions = "00" * 16

    def probe(job, payload, timeout_ms):
        if threading.current_thread() is threading.main_thread():
            raise AssertionError("run_pow 在事件循环线程上被调用")
        calls.append(threading.current_thread())
        return json.dumps({"solutions": solutions}).encode("utf-8")

    monkeypatch.setattr(pow_friendly, "run_pow", probe)
    # 绕过原生库探测：本用例只关心 run_pow 的调用线程。
    monkeypatch.setattr(pow_friendly, "_library_path", lambda: "/nonexistent/libpowsolve.so")

    page = _FakePage(
        [
            _state(legacy=True, puzzle=PUZZLE_ATTR),
            _state(legacy=True, puzzle=PUZZLE_ATTR, verified=True),
        ]
    )

    assert run(solve_friendly(page, Budget(500), poll_ms=1)) == "ok"
    assert len(calls) == 1
    assert calls[0] is not threading.main_thread()
    # 源不写回 DOM：本地解只用来证明协议完整，真正的 token 由 widget 自己生成。
    assert [click.selector for click in page.clicks] == [".frc-captcha .frc-button"]


# ---------------------------------------------------------------- 状态探针契约


def test_probe_uses_the_source_selectors():
    page = _FakePage(_state(verified=True))
    assert run(solve_friendly(page, Budget(500), poll_ms=1)) == "ok"
    script = page.scripts[0]
    assert 'input[name="frc-captcha-solution"], input[name="frc-captcha-response"]' in script
    assert '".frc-captcha"' in script
    assert '".frc-button"' in script
    assert '"completed"' in script
    assert "length > 20" in script
    assert 'startsWith(".")' in script


def test_probe_failure_is_treated_as_no_widget():
    page = _FakePage(_state(), probe_error=RuntimeError("navigation in progress"))
    assert run(solve_friendly(page, Budget(5000), poll_ms=1)) == "captcha-required"
    assert page.start_calls == 0


def test_probe_and_start_run_in_the_page_main_world():
    """``frcWidget``/``getState``/``start`` 都在页面世界，两个探针都必须带 ``mw:``。"""
    page = _FakePage([_state(can_start=True), _state(can_start=True, verified=True)])
    assert run(solve_friendly(page, Budget(500), poll_ms=1)) == "ok"

    assert page.scripts[0].startswith("mw:")
    start_script = next(item for item in page.scripts if "friendly-start" in item)
    assert start_script.startswith("mw:")


# ---------------------------------------------------------------- 预算


def test_expired_budget_is_timeout_without_touching_the_page(monkeypatch):
    local = _LocalSolve(bytes(16))
    monkeypatch.setattr(friendly_solver, "solve_friendly_v1", local)
    page = _FakePage(_state(legacy=True, puzzle=PUZZLE_ATTR))

    assert run(solve_friendly(page, Budget(0), poll_ms=1)) == "timeout"
    assert page.probe_calls == 0
    assert local.calls == 0


# ---------------------------------------------------------------- 提交形态


def test_response_matches_the_upstream_submission_shape():
    """``friendlyCaptchaPow.ts:72-79``：``sig.puzzle.solutions.diagnostics``。"""
    solutions = bytes(range(16))
    response = build_friendly_response(SIGNATURE, PUZZLE, solutions, 1500)

    parts = response.split(".")
    assert len(parts) == 4
    assert parts[0] == SIGNATURE
    assert base64.b64decode(parts[1]) == PUZZLE
    assert base64.b64decode(parts[2]) == solutions
    # diagnostics = [0x01, elapsedSec 大端 u16]，秒数向上取整。
    assert base64.b64decode(parts[3]) == bytes([0x01, 0x00, 0x02])


def test_response_diagnostics_cap_at_u16():
    response = build_friendly_response(SIGNATURE, PUZZLE, bytes(8), 65_535_000)
    diagnostics = base64.b64decode(response.split(".")[3])
    assert diagnostics == bytes([0x01, 0xFF, 0xFF])


def test_response_seconds_round_up_like_the_source():
    response = build_friendly_response(SIGNATURE, PUZZLE, bytes(8), 1)
    assert base64.b64decode(response.split(".")[3]) == bytes([0x01, 0x00, 0x01])
    assert math.ceil(1 / 1000) == 1
