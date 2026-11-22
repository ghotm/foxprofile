"""Per-profile fingerprint persistence.

Camoufox generates a fresh fingerprint on every launch unless one is passed
in. A profile that keeps its cookies but changes screen, GPU and fonts on each
launch looks like a spoofed browser, so the first launch generates a
fingerprint and every later launch reuses it from the profile's data dir.
"""

import json
import math
import os
import pathlib
from typing import Any

from ...core.config import FINGERPRINT_FILE
from ...core.logging import get_logger

logger = get_logger("browser.fingerprint")


def fingerprint_path(profile_dir: str) -> str:
    return os.path.join(profile_dir, FINGERPRINT_FILE)


# Xvfb 屏的边长上限；超过它说明指纹离谱，宁可回退也不要开一块不可用的屏。
_MAX_DISPLAY_SIDE = 8192


def display_geometry(fp: dict[str, Any] | None) -> str | None:
    """由指纹的 screen CSS 尺寸与 devicePixelRatio 算出 Xvfb 屏尺寸。

    指纹用 CSS 像素描述屏幕，真实显示器按 ``devicePixelRatio`` 放大：
    screen 1536x864 @ 1.25 实际是 1920x1080 设备像素。Xvfb 屏按 CSS 尺寸开
    会比浏览器外框还小，窗口右侧和下方就被裁掉（noVNC 里只看到一部分），
    所以这里返回 ``"WxHx24"`` 形式的设备像素尺寸，供调用方传给 Xvfb。

    指纹缺失、字段不是有限数字、dpr 非正，或推导结果超过 8192 像素时返回
    ``None``，由调用方回退到配置值；本函数不抛异常。
    """
    if not isinstance(fp, dict):
        return None
    screen = fp.get("screen")
    window = fp.get("window")
    if not isinstance(screen, dict) or not isinstance(window, dict):
        return None

    values = (
        screen.get("width"),
        screen.get("height"),
        window.get("devicePixelRatio"),
    )
    # bool 是 int 的子类，但 True 不是可信的像素值。
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in values):
        return None
    try:
        width, height, dpr = (float(v) for v in values)
    except (OverflowError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (width, height, dpr)):
        return None
    if width <= 0 or height <= 0 or dpr <= 0:
        return None

    scaled_width = width * dpr
    scaled_height = height * dpr
    if not (math.isfinite(scaled_width) and math.isfinite(scaled_height)):
        return None
    device_width = round(scaled_width)
    device_height = round(scaled_height)
    if device_width > _MAX_DISPLAY_SIDE or device_height > _MAX_DISPLAY_SIDE:
        return None
    return f"{device_width}x{device_height}x24"


def load_or_create(profile_dir: str, os_type: str) -> dict[str, Any]:
    """Return the profile's saved fingerprint, generating it on first use."""
    path = pathlib.Path(fingerprint_path(profile_dir))
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("os") == os_type and isinstance(data.get("fingerprint"), dict):
                return data["fingerprint"]
            logger.info("Fingerprint OS changed for %s, regenerating", profile_dir)
        except (OSError, ValueError) as e:
            logger.warning("Unreadable fingerprint in %s (%s), regenerating", path, e)

    from camoufox.fingerprints import generate_fingerprint

    fingerprint = generate_fingerprint(os=os_type)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"os": os_type, "fingerprint": fingerprint}),
        encoding="utf-8",
    )
    logger.info("Generated fingerprint for %s (%s)", profile_dir, os_type)
    return fingerprint


# The Chrome engine's equivalent of fingerprint.json (chrome_engine/persona.py).
CHROME_PERSONA_FILE = "chrome_persona.json"
# The locale kept for the exit IP's country, both engines (chrome_engine/geo.py).
GEO_LOCALE_FILE = "geo_locale.json"
# Files that make up a profile's identity rather than its browser data.
IDENTITY_FILES = (FINGERPRINT_FILE, CHROME_PERSONA_FILE, GEO_LOCALE_FILE)
_NAVIGATOR_PLATFORM = {"windows": "Win32", "macos": "MacIntel", "linux": "Linux x86_64"}


def reset(profile_dir: str) -> bool:
    """Delete the saved fingerprint so the next launch generates a new one."""
    removed = False
    for name in IDENTITY_FILES:
        path = pathlib.Path(profile_dir) / name
        if path.exists():
            path.unlink()
            removed = True
    return removed


_summary_cache: dict[str, tuple[float, dict[str, Any] | None]] = {}


def summary(profile_dir: str) -> dict[str, Any] | None:
    """Return the headline values of the saved fingerprint, if any.

    Cached by file mtime: the UI asks for every visible card on each refresh
    and the file is a few hundred KB.
    """
    path = pathlib.Path(fingerprint_path(profile_dir))
    reader = _read_summary
    if not path.exists():
        path = pathlib.Path(profile_dir) / CHROME_PERSONA_FILE
        reader = _read_chrome_summary
    try:
        mtime = path.stat().st_mtime
    except OSError:
        _summary_cache.pop(str(path), None)
        return None
    cached = _summary_cache.get(str(path))
    if cached and cached[0] == mtime:
        return cached[1]
    result = reader(path)
    _summary_cache[str(path)] = (mtime, result)
    return result


def _read_summary(path: pathlib.Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    fp = data.get("fingerprint", {})
    navigator = fp.get("navigator", {}) or {}
    screen = fp.get("screen", {}) or {}
    # The stored userAgent carries the generator's Firefox version; Camoufox
    # rewrites it to the installed version at launch, so it is not reported.
    return {
        "os": data.get("os"),
        "platform": navigator.get("platform"),
        "screen": f"{screen.get('width')}x{screen.get('height')}" if screen.get("width") else None,
        "hardware_concurrency": navigator.get("hardwareConcurrency"),
    }


def _read_chrome_summary(path: pathlib.Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    platform = data.get("platform")
    return {
        "os": platform,
        "platform": _NAVIGATOR_PLATFORM.get(platform),
        # The Chrome engine sets the screen only when headless; headed it is the
        # real monitor, so there is no stored value to report.
        "screen": None,
        "hardware_concurrency": data.get("hardware_concurrency"),
    }
