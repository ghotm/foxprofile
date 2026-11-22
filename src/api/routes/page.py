"""Control the pages of a running profile: navigate, read, click, type, capture."""

from __future__ import annotations

import base64
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from ...services.browser.launcher import BrowserControlError
from ..dependencies import get_activity_tracker, get_browser_launcher, get_profile_manager
from ..helpers import require_camoufox_engine, require_profile
from ..schemas.page import (
    CaptchaDetectResponse,
    CaptchaSolveRequest,
    CaptchaSolveResponse,
    ClickAtRequest,
    ClickRequest,
    EvaluateRequest,
    KeyboardTypeRequest,
    NavigateRequest,
    PressRequest,
    TabNewRequest,
    TypeRequest,
    WaitRequest,
)

if TYPE_CHECKING:
    from ...interfaces import IBrowserLauncher, IProfileManager

router = APIRouter(prefix="/browser/{name}/page", tags=["page"])


def _run(
    name: str,
    pm: IProfileManager,
    bl: IBrowserLauncher,
    tracker,
    action: str,
    params: dict[str, Any] | None = None,
    timeout: float = 60,
) -> Any:
    require_profile(name, pm)
    if bl.is_locked(name):
        # 外部 ws 客户端占用期间，REST/MCP 不插手页面操作。
        raise HTTPException(status_code=409, detail="profile_busy")
    # A page action from REST/MCP is real activity: reset the idle clock even
    # though no WebSocket client is attached.
    tracker.touch(name)
    try:
        return bl.control(name, action, params or {}, timeout=timeout)
    except BrowserControlError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e


_PM = Depends(get_profile_manager)
_BL = Depends(get_browser_launcher)
_AT = Depends(get_activity_tracker)


@router.post("/navigate")
def navigate(name: str, body: NavigateRequest, pm=_PM, bl=_BL, tracker=_AT) -> dict:
    """Open a URL (http, https or about:) in the active tab.

    `handle_challenge=true` waits out a detected bot challenge before returning
    and adds a `challenge` key (type, resolution, solved, reason).
    """
    # 挑战预算 45 秒，加上 goto 与终态复核，可能超过默认的 60 秒动作超时：
    # 唯一需要放宽的动作，避免慢站点返回 504 而不是带 resolution 的结果。
    timeout = 90 if body.handle_challenge else 60
    return _run(name, pm, bl, tracker, "navigate", body.model_dump(), timeout=timeout)


@router.post("/back")
def back(name: str, pm=_PM, bl=_BL, tracker=_AT) -> dict:
    return _run(name, pm, bl, tracker, "back")


@router.get("/snapshot")
def snapshot(
    name: str, max_chars: int = Query(40_000, ge=500, le=200_000), pm=_PM, bl=_BL, tracker=_AT
) -> dict:
    """Accessibility tree of the active tab, the best view for choosing selectors."""
    return _run(name, pm, bl, tracker, "snapshot", {"max_chars": max_chars})


@router.get("/text")
def text(
    name: str,
    selector: str = "body",
    max_chars: int = Query(40_000, ge=500, le=200_000),
    pm=_PM,
    bl=_BL,
    tracker=_AT,
) -> dict:
    return _run(name, pm, bl, tracker, "text", {"selector": selector, "max_chars": max_chars})


@router.post("/click")
def click(name: str, body: ClickRequest, pm=_PM, bl=_BL, tracker=_AT) -> dict:
    """Click the first element matching a Playwright selector (CSS, text=, role=)."""
    return _run(name, pm, bl, tracker, "click", body.model_dump())


@router.post("/type")
def type_text(name: str, body: TypeRequest, pm=_PM, bl=_BL, tracker=_AT) -> dict:
    return _run(name, pm, bl, tracker, "type", body.model_dump())


@router.post("/press")
def press(name: str, body: PressRequest, pm=_PM, bl=_BL, tracker=_AT) -> dict:
    return _run(name, pm, bl, tracker, "press", body.model_dump())


@router.post("/click-at")
def click_at(name: str, body: ClickAtRequest, pm=_PM, bl=_BL, tracker=_AT) -> dict:
    """Click viewport coordinates (as on a non-full-page screenshot)."""
    return _run(name, pm, bl, tracker, "click_at", body.model_dump())


@router.post("/keyboard")
def keyboard_type(name: str, body: KeyboardTypeRequest, pm=_PM, bl=_BL, tracker=_AT) -> dict:
    """Type text into the focused element."""
    return _run(name, pm, bl, tracker, "keyboard_type", body.model_dump())


@router.post("/wait")
def wait_for(name: str, body: WaitRequest, pm=_PM, bl=_BL, tracker=_AT) -> dict:
    return _run(name, pm, bl, tracker, "wait_for", body.model_dump())


@router.get("/screenshot", responses={200: {"content": {"image/png": {}}}})
def screenshot(
    name: str,
    full_page: bool = False,
    format: str = Query("png", pattern="^(png|json)$"),
    pm=_PM,
    bl=_BL,
    tracker=_AT,
) -> Any:
    """PNG of the active tab; `format=json` returns it base64-encoded with url and title."""
    result = _run(name, pm, bl, tracker, "screenshot", {"full_page": full_page})
    if format == "json":
        return result
    return Response(
        base64.b64decode(result["png_base64"]),
        media_type="image/png",
        headers={"Cache-Control": "no-store"},
    )


@router.post("/evaluate")
def evaluate(name: str, body: EvaluateRequest, pm=_PM, bl=_BL, tracker=_AT) -> dict:
    """Run JavaScript in the active tab and return its JSON-serialisable result."""
    return _run(name, pm, bl, tracker, "evaluate", body.model_dump())


@router.get("/tabs")
def tabs(name: str, pm=_PM, bl=_BL, tracker=_AT) -> dict:
    return _run(name, pm, bl, tracker, "tabs")


@router.post("/tabs")
def tab_new(name: str, body: TabNewRequest, pm=_PM, bl=_BL, tracker=_AT) -> dict:
    return _run(name, pm, bl, tracker, "tab_new", body.model_dump())


@router.post("/tabs/{index}/select")
def tab_select(name: str, index: int, pm=_PM, bl=_BL, tracker=_AT) -> dict:
    return _run(name, pm, bl, tracker, "tab_select", {"index": index})


@router.delete("/tabs/{index}")
def tab_close(name: str, index: int, pm=_PM, bl=_BL, tracker=_AT) -> dict:
    return _run(name, pm, bl, tracker, "tab_close", {"index": index})


@router.post(
    "/detect-captcha",
    response_model=CaptchaDetectResponse,
)
def detect_captcha(name: str, pm=_PM, bl=_BL, tracker=_AT) -> CaptchaDetectResponse:
    """Which supported captcha the active tab currently shows, null when none."""
    require_camoufox_engine(name, pm, "captcha solving")
    return CaptchaDetectResponse(**_run(name, pm, bl, tracker, "detect_captcha"))


@router.post(
    "/solve-captcha",
    response_model=CaptchaSolveResponse,
)
def solve_captcha(
    name: str, body: CaptchaSolveRequest, pm=_PM, bl=_BL, tracker=_AT
) -> CaptchaSolveResponse:
    """Solve a captcha of `kind` in the active tab; the token is applied in the page."""
    require_camoufox_engine(name, pm, "captcha solving")
    return CaptchaSolveResponse(**_run(name, pm, bl, tracker, "solve_captcha", {"kind": body.kind}))
