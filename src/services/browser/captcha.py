"""The CAPTCHA addon a profile's browser launch injects, and detect / solve.

`addons_for` answers which addon directories a launch needs, so the runner can
stay free of the library's import cost when the switch is off. `detect` and
`solve` bridge to playwright-captcha; every library import there is local, so
this module imports (and the runner boots) without it installed.
"""

from __future__ import annotations

from typing import Any

# The package that ships the addon directory; the launch needs the directory.
CAPTCHA_ADDON = "playwright_captcha"

# kind -> (needs an API key, playwright-captcha CaptchaType member name).
# The member name is resolved inside the functions, so importing this module
# does not require the library.
SUPPORTED: dict[str, tuple[bool, str]] = {
    "turnstile": (False, "CLOUDFLARE_TURNSTILE"),
    "interstitial": (False, "CLOUDFLARE_INTERSTITIAL"),
    "recaptcha_v2": (True, "RECAPTCHA_V2"),
    "recaptcha_v3": (True, "RECAPTCHA_V3"),
    "cutcaptcha": (True, "CUTCAPTCHA"),
}

# The interstitial detector blocks up to its timeout and then raises when the
# challenge is absent, so it is probed last; the rest return quickly.
DETECT_ORDER = ("turnstile", "recaptcha_v2", "recaptcha_v3", "cutcaptcha", "interstitial")


class UnsupportedCaptcha(RuntimeError):
    pass


class CaptchaConfigError(RuntimeError):
    pass


def addons_for(profile: Any) -> list[str]:
    """Addon directories to inject for `profile` (none while the switch is off)."""
    if not getattr(profile, "captcha", False):
        return []
    from pathlib import Path

    # The package's top level does not re-export this (its __all__ lists only
    # the solver classes); the library itself imports it from here.
    from playwright_captcha.utils.camoufox_add_init_script.add_init_script import (
        get_addon_path,
    )

    path = Path(get_addon_path())
    if not (path / "manifest.json").is_file():
        # A missing addon fails every solve at runtime; say so at launch time.
        raise CaptchaConfigError(f"playwright-captcha addon not found: {path}")
    return [str(path)]


def _captcha_type(kind: str) -> Any:
    from playwright_captcha.types import CaptchaType

    try:
        return CaptchaType[SUPPORTED[kind][1]]
    except KeyError as e:
        # An older playwright-captcha (PyPI 0.1.5) has no CUTCAPTCHA member;
        # a bare KeyError would reach the caller as a nameless 422.
        raise UnsupportedCaptcha(
            f"captcha kind '{kind}' is not supported by the installed playwright-captcha version"
        ) from e


def _click_solver(page: Any) -> Any:
    from playwright_captcha import ClickSolver, FrameworkType

    # The addon launch options (main_world_eval + addons) are what make the
    # CAMOUFOX framework mode work; the runner injects them when the switch is on.
    return ClickSolver(framework=FrameworkType.CAMOUFOX, page=page, max_attempts=3, attempt_delay=5)


def _api_solver(page: Any, api_key: str) -> Any:
    from playwright_captcha import FrameworkType, TwoCaptchaSolver
    from twocaptcha import AsyncTwoCaptcha

    return TwoCaptchaSolver(
        framework=FrameworkType.CAMOUFOX,
        page=page,
        async_two_captcha_client=AsyncTwoCaptcha(api_key),
    )


async def detect(page: Any) -> str | None:
    """Which supported captcha `page` currently shows, or None.

    Tried in the order of `DETECT_ORDER`; the click solver detects every type,
    so probing needs no API key.
    """
    from playwright_captcha.utils.exceptions import CaptchaDataDetectionError

    solver = _click_solver(page)
    try:
        await solver.prepare()
        for kind in DETECT_ORDER:
            try:
                data = await solver.detect_captcha_data(page, _captcha_type(kind))
            except CaptchaDataDetectionError:
                # Only the interstitial detector raises, after its timeout,
                # when the challenge is absent: keep looking past it.
                continue
            if data:
                return kind
    finally:
        await solver.cleanup()
    return None


async def solve(page: Any, kind: str, api_key: str = "") -> bool:
    """Solve `kind` on `page`; API-based tokens are applied in the page."""
    if kind not in SUPPORTED:
        raise UnsupportedCaptcha(f"Unsupported captcha kind: {kind}")
    needs_api_key = SUPPORTED[kind][0]
    if needs_api_key and not api_key:
        raise CaptchaConfigError("TWOCAPTCHA_API_KEY is not set")

    from playwright_captcha.utils.exceptions import CaptchaAlreadySolvedException

    solver = _api_solver(page, api_key) if needs_api_key else _click_solver(page)
    try:
        await solver.prepare()
        await solver.solve_captcha(captcha_container=page, captcha_type=_captcha_type(kind))
    except CaptchaAlreadySolvedException:
        # The page had already passed the challenge; that is a success.
        return True
    finally:
        await solver.cleanup()
    return True
