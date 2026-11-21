"""The CAPTCHA addon a profile's browser launch injects, and detect / solve.

`addons_for` answers which addon directories a launch needs, so the runner can
stay free of the library's import cost when the switch is off. `detect` and
`solve` bridge to playwright-captcha; every library import there is local, so
this module imports (and the runner boots) without it installed.
"""

from __future__ import annotations

import os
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

# Most specific DOM first: cutcaptcha's widget and Cloudflare's markers are
# narrow, while the reCAPTCHA v2 detector accepts any [data-sitekey] (which a
# turnstile or cutcaptcha widget also carries) and v3 accepts any
# iframe[title="reCAPTCHA"] (which v2 also renders). The interstitial detector
# blocks up to its timeout and then raises when the challenge is absent, so it
# is probed last; the rest return quickly.
DETECT_ORDER = ("cutcaptcha", "turnstile", "recaptcha_v2", "recaptcha_v3", "interstitial")

# Cloudflare-only markup, required on top of the library's detector before a
# page is called turnstile: the generic [data-sitekey] match alone also fires
# for reCAPTCHA v2 and CutCaptcha widgets.
_TURNSTILE_MARKERS = (
    'iframe[src*="challenges.cloudflare.com"]',
    ".cf-turnstile",
    "#cf-turnstile",
)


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
    # prepare() writes the solver scripts into <addon>/scripts/, so an install
    # owned by root (a Docker image installed without the chmod in the
    # Dockerfile) fails every detect/solve with a PermissionError inside
    # site-packages. Report the real cause at launch time instead.
    if not os.access(path, os.W_OK):
        raise CaptchaConfigError(f"playwright-captcha addon directory is not writable: {path}")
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


async def _has_cloudflare_markers(page: Any) -> bool:
    """Whether `page` shows markup only Cloudflare's turnstile produces.

    Heuristic by design: a DOM read that fails is treated as "no marker" and
    the next detector gets its chance.
    """
    for selector in _TURNSTILE_MARKERS:
        try:
            if await page.locator(selector).count():
                return True
        except Exception:  # noqa: BLE001 - a closed/odd page must not crash detect
            continue
    return False


async def detect(page: Any) -> str | None:
    """Which supported captcha `page` currently shows, or None.

    Heuristic DOM-based detection: each kind's playwright-captcha detector is
    tried in `DETECT_ORDER` (most specific first), and turnstile additionally
    needs Cloudflare-only markup because its detector matches every
    `[data-sitekey]` widget. A page it cannot classify yields None, so callers
    may still need to pick the kind by hand. The click solver detects every
    type, so probing needs no API key.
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
            if not data:
                continue
            if kind == "turnstile" and not await _has_cloudflare_markers(page):
                # A v2 / CutCaptcha widget also carries data-sitekey; without
                # Cloudflare markup this is not turnstile, keep probing.
                continue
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
