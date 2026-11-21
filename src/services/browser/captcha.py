"""The CAPTCHA addon a profile's browser launch injects.

Solving lives in the control layer; this module only answers which addon
directories a launch needs, so the runner can stay free of the library's
import cost when the switch is off.
"""

from __future__ import annotations

from typing import Any

# The package that ships the addon directory; the launch needs the directory.
CAPTCHA_ADDON = "playwright_captcha"


def addons_for(profile: Any) -> list[str]:
    """Addon directories to inject for `profile` (none while the switch is off)."""
    if not getattr(profile, "captcha", False):
        return []
    from playwright_captcha import get_addon_path

    return [get_addon_path()]
