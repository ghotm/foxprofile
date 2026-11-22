"""Xvfb 屏尺寸必须等于指纹声明的设备像素。

Camoufox 的指纹用 CSS 像素描述 screen 与 window，真实显示器按 devicePixelRatio
放大。Xvfb 屏若按 CSS 尺寸开，浏览器外框就会超出屏幕，noVNC 里只能看到左上角。
"""

import pytest

from src.services.browser.fingerprint import display_geometry


def _fingerprint(width=1920, height=1080, dpr=1):
    return {
        "screen": {
            "width": width,
            "height": height,
            "availWidth": width,
            "availHeight": height - 48,
        },
        "window": {
            "innerWidth": width,
            "innerHeight": height - 120,
            "outerWidth": width + 16,
            "outerHeight": height - 60,
            "devicePixelRatio": dpr,
        },
    }


@pytest.mark.parametrize(
    ("width", "height", "dpr", "expected"),
    [
        # 实测样本：screen CSS * dpr 就是 Xvfb 应开的设备像素。
        pytest.param(1920, 1080, 1, "1920x1080x24", id="1080p-dpr1"),
        pytest.param(1536, 864, 1.25, "1920x1080x24", id="1080p-dpr1.25"),
        pytest.param(1920, 1080, 1, "1920x1080x24", id="1080p-dpr1-repeat"),
        # 常见的 720p CSS 屏在 1.5 倍缩放下同样是 1080p 设备像素。
        pytest.param(1280, 720, 1.5, "1920x1080x24", id="720p-dpr1.5"),
        pytest.param(1440, 900, 2, "2880x1800x24", id="macbook-retina"),
    ],
)
def test_screen_css_times_dpr_is_the_device_screen(width, height, dpr, expected):
    assert display_geometry(_fingerprint(width, height, dpr)) == expected


def test_a_real_fingerprint_shape_is_accepted():
    """完整 fingerprint.json 形状（取自实测 profile 的 screen / window 段）。"""
    fp = {
        "browser": "firefox",
        "navigator": {"platform": "Win32", "hardwareConcurrency": 8},
        "screen": {
            "availWidth": 1536,
            "availHeight": 816,
            "availLeft": 0,
            "availTop": 0,
            "width": 1536,
            "height": 864,
            "colorDepth": 24,
            "pixelDepth": 24,
        },
        "window": {
            "innerWidth": 1280,
            "innerHeight": 720,
            "outerWidth": 1536,
            "outerHeight": 816,
            "devicePixelRatio": 1.25,
            "screenX": 0,
            "screenY": 0,
            "pageYOffset": 0,
        },
    }

    assert display_geometry(fp) == "1920x1080x24"


@pytest.mark.parametrize(
    "fp",
    [
        pytest.param(None, id="none"),
        pytest.param({}, id="empty"),
        pytest.param({"window": {"devicePixelRatio": 1}}, id="no-screen"),
        pytest.param({"screen": {"width": 1920, "height": 1080}}, id="no-window"),
        pytest.param({"screen": {"width": 1920, "height": 1080}, "window": {}}, id="no-dpr"),
        pytest.param(
            {"screen": {"width": 1920, "height": 1080}, "window": {"devicePixelRatio": 0}},
            id="dpr-zero",
        ),
        pytest.param(
            {"screen": {"width": 1920, "height": 1080}, "window": {"devicePixelRatio": -1}},
            id="dpr-negative",
        ),
        pytest.param(
            {
                "screen": {"width": 1920, "height": 1080},
                "window": {"devicePixelRatio": "1.25"},
            },
            id="dpr-string",
        ),
        pytest.param(
            {
                "screen": {"width": "1920", "height": 1080},
                "window": {"devicePixelRatio": 1},
            },
            id="width-string",
        ),
        pytest.param(
            {
                "screen": {"width": 1920, "height": None},
                "window": {"devicePixelRatio": 1},
            },
            id="height-none",
        ),
        pytest.param(
            {
                "screen": {"width": float("nan"), "height": 1080},
                "window": {"devicePixelRatio": 1},
            },
            id="width-nan",
        ),
        pytest.param(
            {
                "screen": {"width": 1920, "height": 1080},
                "window": {"devicePixelRatio": float("inf")},
            },
            id="dpr-inf",
        ),
        pytest.param(
            {
                "screen": {"width": 1920, "height": 1080},
                "window": {"devicePixelRatio": True},
            },
            id="dpr-bool",
        ),
        pytest.param("not-a-dict", id="not-a-dict"),
    ],
)
def test_missing_or_invalid_values_return_none(fp):
    assert display_geometry(fp) is None


@pytest.mark.parametrize(
    ("width", "height", "dpr"),
    [
        (8193, 1080, 1),
        (1920, 8193, 1),
        (4096, 4096, 4),
    ],
)
def test_absurd_screen_sizes_return_none(width, height, dpr):
    """异常指纹不能把 Xvfb 撑到不可用；调用方回退到配置值。"""
    assert display_geometry(_fingerprint(width, height, dpr)) is None
