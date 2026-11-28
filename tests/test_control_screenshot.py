"""``PageController.screenshot`` 的格式 / 质量 / scale 行为。

截图必须固定 ``scale="css"``：图像像素等于 CSS 像素，面板把图像坐标直接
交给 ``click_at`` 才不会在 DPR≠1 时偏移。jpeg 时 quality 透传并 clamp，
png 时忽略（传给 Playwright 的是 None）。png 仍保留 ``png_base64`` 以兼容
MCP 的 ``browser_screenshot``。
"""

from __future__ import annotations

import asyncio
import base64

import pytest

from src.services.browser.control import ControlError, PageController


class ShotPage:
    """只实现截图路径用到的接口，并记录 screenshot() 的 kwargs。"""

    def __init__(self, url: str = "about:blank") -> None:
        self.url = url
        self.closed = False
        self.scroll_height = 0
        self.screenshot_calls: list[dict] = []

    def is_closed(self) -> bool:
        return self.closed

    async def title(self) -> str:
        return "T"

    async def evaluate(self, script: str) -> int:
        # full_page 的高度守卫读 scrollHeight。
        return self.scroll_height

    async def screenshot(self, **kwargs):
        self.screenshot_calls.append(kwargs)
        return b"frame-bytes"


class ShotContext:
    def __init__(self) -> None:
        self.pages = [ShotPage()]

    async def new_page(self):
        page = ShotPage()
        self.pages.append(page)
        return page


def run(coro):
    return asyncio.run(coro)


def test_screenshot_defaults_to_png_at_css_scale() -> None:
    ctx = ShotContext()
    c = PageController(ctx)

    result = run(c.screenshot())

    assert ctx.pages[0].screenshot_calls == [
        {"full_page": False, "type": "png", "quality": None, "scale": "css"}
    ]
    encoded = base64.b64encode(b"frame-bytes").decode()
    assert result["image_format"] == "png"
    assert result["image_base64"] == encoded
    # 兼容键：MCP browser_screenshot 仍读 png_base64。
    assert result["png_base64"] == encoded


def test_screenshot_jpeg_passes_quality_and_keeps_css_scale() -> None:
    ctx = ShotContext()
    c = PageController(ctx)

    result = run(c.screenshot(image_format="jpeg", quality=60))

    assert ctx.pages[0].screenshot_calls == [
        {"full_page": False, "type": "jpeg", "quality": 60, "scale": "css"}
    ]
    assert result["image_format"] == "jpeg"
    assert result["image_base64"] == base64.b64encode(b"frame-bytes").decode()
    # jpeg 时名字会误导，不再带 png_base64。
    assert "png_base64" not in result


def test_screenshot_png_ignores_quality() -> None:
    ctx = ShotContext()
    c = PageController(ctx)

    run(c.screenshot(image_format="png", quality=90))

    # png 没有 quality 参数：即使调用方传了，也要传 None 给 Playwright。
    assert ctx.pages[0].screenshot_calls[0]["quality"] is None
    assert ctx.pages[0].screenshot_calls[0]["type"] == "png"


def test_screenshot_rejects_unknown_format() -> None:
    ctx = ShotContext()
    c = PageController(ctx)

    with pytest.raises(ControlError, match="不支持的截图格式"):
        run(c.screenshot(image_format="webp"))
    # 参数非法时不应触碰页面。
    assert ctx.pages[0].screenshot_calls == []


@pytest.mark.parametrize(("quality", "expected"), [(0, 1), (-5, 1), (300, 100), (1000, 100)])
def test_screenshot_clamps_jpeg_quality(quality: int, expected: int) -> None:
    ctx = ShotContext()
    c = PageController(ctx)

    run(c.screenshot(image_format="jpeg", quality=quality))

    assert ctx.pages[0].screenshot_calls[0]["quality"] == expected


def test_screenshot_jpeg_without_quality_leaves_playwright_default() -> None:
    ctx = ShotContext()
    c = PageController(ctx)

    run(c.screenshot(image_format="jpeg"))

    assert ctx.pages[0].screenshot_calls[0]["quality"] is None
