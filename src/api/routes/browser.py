from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from ...core import config
from ...core.config import LAUNCH_WAIT_TIMEOUT
from ...core.logging import get_logger
from ...services.browser.launcher import BrowserControlError, ProfileBusyError
from ..dependencies import get_browser_launcher, get_event_bus, get_profile_manager
from ..helpers import require_camoufox_engine, require_profile
from ..schemas.browser import (
    BrowserStatusResponse,
    LaunchResponse,
    RunningBrowsersResponse,
    WsEndpointResponse,
    WsLockResponse,
)
from ..schemas.common import ErrorResponse, SuccessResponse

if TYPE_CHECKING:
    from ...core.events import EventBus
    from ...interfaces import IBrowserLauncher, IProfileManager

logger = get_logger("api.browser")

router = APIRouter(prefix="/browser", tags=["browser"])


def _api_log(msg: str) -> None:
    logger.info("[browser] %s", msg)


def _public_host(request: Request) -> str:
    """对外主机名：PUBLIC_WS_HOST 优先，否则用请求 Host 头（host 参数会去掉端口）。"""
    return config.PUBLIC_WS_HOST or request.headers.get("host", "")


@router.get("", response_model=RunningBrowsersResponse)
def list_running(
    bl: IBrowserLauncher = Depends(get_browser_launcher),
) -> RunningBrowsersResponse:
    names = sorted(bl.running_profile_names())
    return RunningBrowsersResponse(running=names, count=len(names))


@router.get(
    "/{name}/status",
    response_model=BrowserStatusResponse,
    responses={404: {"model": ErrorResponse}},
)
def browser_status(
    name: str,
    pm: IProfileManager = Depends(get_profile_manager),
    bl: IBrowserLauncher = Depends(get_browser_launcher),
) -> BrowserStatusResponse:
    require_profile(name, pm)
    return BrowserStatusResponse(name=name, is_running=bl.is_running(name))


@router.post(
    "/{name}/launch",
    response_model=LaunchResponse,
    responses={
        404: {"model": ErrorResponse},
        409: {"model": ErrorResponse},
        502: {"model": LaunchResponse},
    },
)
def launch_browser(
    name: str,
    response: Response,
    wait: bool = Query(
        True,
        description=(
            "If true (default), block until the browser is ready or has failed, "
            f"up to {LAUNCH_WAIT_TIMEOUT}s (FOXPROFILE_LAUNCH_TIMEOUT). "
            "Pass wait=false to return 202 immediately and poll GET /{name}/status."
        ),
    ),
    pm: IProfileManager = Depends(get_profile_manager),
    bl: IBrowserLauncher = Depends(get_browser_launcher),
    bus: EventBus = Depends(get_event_bus),
) -> LaunchResponse:
    profile = require_profile(name, pm)
    if bl.is_locked(name):
        # 外部客户端占用期间不接受新的 launch，避免抢占同一个 profile。
        raise HTTPException(status_code=409, detail="profile_busy")
    if bl.is_running(name):
        raise HTTPException(status_code=409, detail="Browser already running")

    def _on_ready() -> None:
        bus.emit()

    def _on_stop() -> None:
        bus.emit()

    try:
        started = bl.start_thread(profile, _api_log, on_ready=_on_ready, on_stop=_on_stop)
    except ProfileBusyError as e:
        raise HTTPException(status_code=409, detail="Profile is busy") from e
    if not started:
        raise HTTPException(status_code=409, detail="Browser already running")
    logger.info("API launched browser for: %s", name)
    bus.emit()

    if not wait:
        response.status_code = 202
        return LaunchResponse(success=True, message=f"Browser launching for '{name}'")

    ok, error = bl.wait_for_launch(name, LAUNCH_WAIT_TIMEOUT)
    if ok:
        return LaunchResponse(success=True, message=f"Browser started for '{name}'")
    if error == "timeout":
        response.status_code = 202
        return LaunchResponse(
            success=True,
            message=f"Browser for '{name}' is still starting",
        )
    response.status_code = 502
    return LaunchResponse(success=False, message=f"Launch failed: {error}")


@router.post(
    "/{name}/stop",
    response_model=SuccessResponse,
    responses={404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}},
)
def stop_browser(
    name: str,
    pm: IProfileManager = Depends(get_profile_manager),
    bl: IBrowserLauncher = Depends(get_browser_launcher),
    bus: EventBus = Depends(get_event_bus),
) -> SuccessResponse:
    require_profile(name, pm)
    if not bl.is_running(name):
        raise HTTPException(status_code=409, detail="Browser is not running")

    bl.stop_profile(name)
    logger.info("API stopped browser for: %s", name)
    bus.emit()
    return SuccessResponse(message=f"Browser stopped for '{name}'")


@router.get(
    "/{name}/ws",
    response_model=WsEndpointResponse,
    responses={404: {"model": ErrorResponse}},
)
def browser_ws(
    name: str,
    request: Request,
    pm: IProfileManager = Depends(get_profile_manager),
    bl: IBrowserLauncher = Depends(get_browser_launcher),
) -> WsEndpointResponse:
    """外部客户端连接该 profile 的公开 WebSocket 入口（经单端口守门代理）。"""
    require_camoufox_engine(name, pm, "WebSocket access")
    if not bl.is_running(name):
        raise HTTPException(status_code=404, detail="Browser is not running")
    url = bl.ws_url(name, host=_public_host(request))
    if url is None:
        # 非 WS 模式或上游尚未注册：给一个连不上的地址是误导。
        raise HTTPException(
            status_code=404,
            detail="WebSocket access is not available for this profile",
        )
    return WsEndpointResponse(name=name, url=url, locked=bl.is_locked(name))


@router.post(
    "/{name}/ws-lock",
    response_model=WsLockResponse,
    responses={404: {"model": ErrorResponse}},
)
def lock_ws(
    name: str,
    pm: IProfileManager = Depends(get_profile_manager),
    bl: IBrowserLauncher = Depends(get_browser_launcher),
) -> WsLockResponse:
    """显式占用 profile：外部操作期间 REST 的 launch / 页面操作返回 409。"""
    require_camoufox_engine(name, pm, "WebSocket access")
    bl.lock(name)
    logger.info("API locked WebSocket profile: %s", name)
    # 状态是合并值：可能还有外部客户端连着。
    return WsLockResponse(name=name, locked=bl.is_locked(name))


@router.delete(
    "/{name}/ws-lock",
    response_model=WsLockResponse,
    responses={404: {"model": ErrorResponse}},
)
def unlock_ws(
    name: str,
    pm: IProfileManager = Depends(get_profile_manager),
    bl: IBrowserLauncher = Depends(get_browser_launcher),
) -> WsLockResponse:
    """释放显式占用；仍有外部客户端连接时 locked 保持 True。"""
    require_camoufox_engine(name, pm, "WebSocket access")
    bl.unlock(name)
    logger.info("API unlocked WebSocket profile: %s", name)
    return WsLockResponse(name=name, locked=bl.is_locked(name))


@router.get(
    "/{name}/ws-state",
    responses={404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}},
)
def ws_state(
    name: str,
    pm: IProfileManager = Depends(get_profile_manager),
    bl: IBrowserLauncher = Depends(get_browser_launcher),
) -> Any:
    """导出浏览器上下文的 storage state（cookies 与 localStorage），供手动备份。"""
    require_camoufox_engine(name, pm, "WebSocket access")
    try:
        return bl.control(name, "export_state", {})
    except BrowserControlError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e
