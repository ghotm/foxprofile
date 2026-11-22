"""``wait_visible`` 的离线测试。"""

from __future__ import annotations

import asyncio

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


class _RaisingPage(_FakePage):
    def locator(self, selector: str):  # noqa: ANN201 - 测试替身
        raise ValueError("bad selector")


def test_invalid_selector_returns_false():
    page = _RaisingPage(visible=[True])
    assert asyncio.run(wait_visible(page, "!!!", Budget(1000), poll_ms=1)) is False
