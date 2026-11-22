"""``wait_visible`` 的离线测试。"""

from __future__ import annotations

import asyncio
import time

from src.services.challenge.budget import Budget
from src.services.challenge.waiters import wait_visible
from tests.challenge.test_waiters import _FakePage, run


def test_visible_locator_returns_true_immediately():
    page = _FakePage(visible=[True])
    assert run(wait_visible(page, "#ok", Budget(1000), poll_ms=1)) is True
    assert page.visibility_checks == 1


def test_locator_that_never_shows_returns_false():
    page = _FakePage(visible=[False])
    assert run(wait_visible(page, "#never", Budget(20), poll_ms=1)) is False


def test_exhausted_budget_returns_false_without_querying():
    page = _FakePage(visible=[True])
    assert run(wait_visible(page, "#ok", Budget(0), poll_ms=1)) is False
    assert page.visibility_checks == 0


def test_max_wait_ms_caps_polling_even_with_a_large_budget():
    # 预算给 60s、上限只有 20ms：轮询必须在 max_wait_ms 附近停下。
    page = _FakePage(visible=[False])
    started = time.monotonic()
    result = run(wait_visible(page, "#never", Budget(60_000), poll_ms=1, max_wait_ms=20))
    elapsed = time.monotonic() - started
    assert result is False
    assert elapsed < 2.0
    assert page.visibility_checks <= 100


class _RaisingPage(_FakePage):
    def locator(self, selector: str):  # noqa: ANN201 - 测试替身
        raise ValueError("bad selector")


def test_invalid_selector_returns_false():
    page = _RaisingPage(visible=[True])
    assert asyncio.run(wait_visible(page, "!!!", Budget(1000), poll_ms=1)) is False
