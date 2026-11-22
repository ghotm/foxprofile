"""The CAPTCHA addon a profile's browser launch injects, and detect / solve.

`addons_for` answers which addon directories a launch needs, so the runner can
stay free of the library's import cost when the switch is off. `detect` and
`solve` bridge to playwright-captcha; every library import there is local, so
this module imports (and the runner boots) without it installed.
"""

from __future__ import annotations

import os
from typing import Any

from ...core.logging import get_logger

logger = get_logger("browser.captcha")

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

# 库全都没认出来时，用本项目检测层（challenge.detect）的判定结果兜底。
# 只映射点击可解、无需 API key 的两种 Cloudflare 挑战：reCAPTCHA 分不清
# v2/v3，映射过去会让 solve 选错 solver；其余类型（hCaptcha、Imperva 等）
# 也没有对应的点击 solver，一律返回 None。
_FALLBACK_KINDS = {
    "cloudflare-turnstile": "turnstile",
    "cloudflare-interstitial": "interstitial",
}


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


async def _fallback_kind(page: Any) -> str | None:
    """库一个都没认出来时，用本项目自己的检测层再判一次。

    只在“库全都没认出来”之后调用，正常路径不产生额外开销。检测层按
    HTML 判定，比库的 DOM 选择器更耐多元素页面；但它也无法区分 reCAPTCHA
    v2/v3，所以只保守映射 ``_FALLBACK_KINDS`` 里的两类点击挑战。
    """
    try:
        html = await page.content()
    except Exception as e:  # noqa: BLE001 - 读不到页面时降级为“认不出”
        logger.debug("captcha fallback could not read page content: %r", e)
        return None
    from ..challenge.detect import detect_challenge_type

    return _FALLBACK_KINDS.get(detect_challenge_type(html))


async def detect(page: Any) -> str | None:
    """Which supported captcha `page` currently shows, or None.

    Heuristic DOM-based detection: each kind's playwright-captcha detector is
    tried in `DETECT_ORDER` (most specific first), and turnstile additionally
    needs Cloudflare-only markup because its detector matches every
    `[data-sitekey]` widget. A page it cannot classify yields None, so callers
    may still need to pick the kind by hand. The click solver detects every
    type, so probing needs no API key.

    库一个都没认出来时，再用本项目 ``challenge.detect`` 的 HTML 判定兜底一次，
    只映射点击可解、无需 API key 的 turnstile / interstitial。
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
            except Exception as e:  # noqa: BLE001 - 单个检测器的失败不得中断探测
                # 检测是启发式的：库内部用 locator(selector).get_attribute()
                # 取数据，页面上有多个同选择器元素时会撞 Playwright 的
                # strict mode，抛出的是普通 Error 而不是 CaptchaDataDetectionError。
                # 某一类的选择器问题不该让整个探测变成 422，记一条 debug 后
                # 继续探测下一个 kind。
                logger.debug("captcha detector for %s failed: %r", kind, e)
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
    # 库一个都没认出来：用本项目检测层兜底（只认两类点击挑战）。
    return await _fallback_kind(page)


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
