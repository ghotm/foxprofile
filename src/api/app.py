from __future__ import annotations

import contextlib
import pathlib
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse

from ..core.config import API_HOST, API_PORT, API_TOKEN, HEADLESS, WS_MODE, WS_PORT
from ..core.logging import get_logger
from . import mcp_http
from .auth import require_token
from .guard import LocalOnlyGuard
from .routes import (
    browser_router,
    demos,
    mcp_setup_router,
    page_router,
    profiles_router,
    proxy_router,
    settings_router,
    stream_router,
)
from .schemas.common import SuccessResponse

if TYPE_CHECKING:
    from ..core.container import Container

logger = get_logger("api")

API_PREFIX = "/api/v1"
VERSION = "2.5.0"
_PANEL = pathlib.Path(__file__).resolve().parents[1] / "web" / "index.html"
_GUIDE = pathlib.Path(__file__).resolve().parents[1] / "web" / "guide.html"
_FONTS = pathlib.Path(__file__).resolve().parents[1] / "assets" / "fonts"
# Served to the panel without a token: it needs them before login.
_FONT_FILES = {f.name: f for f in _FONTS.glob("*.ttf")}


def create_app(container: Container, self_url: str | None = None) -> FastAPI:
    """Build the FastAPI application.

    `self_url` is where this process's own API is reachable over loopback; the
    MCP endpoint's tools call back into it.
    """
    mcp_route, mcp_lifespan = mcp_http.build(
        self_url or f"http://127.0.0.1:{API_PORT}",
        API_TOKEN,
    )

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        # WS 模式：守门代理占用唯一对外端口，launcher 把每个 profile 的
        # 上游地址注册进来。非 WS 模式不监听，避免和桌面版抢端口。
        gatekeeper = container.gatekeeper if WS_MODE else None
        idle_reaper = container.idle_reaper
        if gatekeeper is not None:
            await gatekeeper.start(API_HOST, WS_PORT)
        await idle_reaper.start()
        try:
            async with mcp_lifespan:
                yield
        finally:
            await idle_reaper.stop()
            if gatekeeper is not None:
                await gatekeeper.stop()

    app = FastAPI(
        lifespan=lifespan,
        title="FoxProfile API",
        description=(
            "REST API for FoxProfile (Camoufox profile manager). When "
            "FOXPROFILE_API_TOKEN is set, send it as `Authorization: Bearer <token>`."
        ),
        version=VERSION,
    )
    app.state.container = container
    if not API_TOKEN:
        # Token-less means local-only: block CSRF and DNS rebinding from websites.
        app.add_middleware(LocalOnlyGuard)

    protected = [Depends(require_token)]
    app.include_router(profiles_router, prefix=API_PREFIX, dependencies=protected)
    app.include_router(browser_router, prefix=API_PREFIX, dependencies=protected)
    app.include_router(page_router, prefix=API_PREFIX, dependencies=protected)
    app.include_router(proxy_router, prefix=API_PREFIX, dependencies=protected)
    app.include_router(mcp_setup_router, prefix=API_PREFIX, dependencies=protected)
    app.include_router(settings_router, prefix=API_PREFIX, dependencies=protected)
    # noVNC lives on the root path and authenticates through its query token.
    app.include_router(stream_router)
    # 验证码 demo 与 /guide 同类：纯测试页，不读写 profile 数据，所以不挂 token。
    app.include_router(demos.router)
    app.router.routes.append(mcp_route)

    @app.get(f"{API_PREFIX}/health", response_model=SuccessResponse, tags=["health"])
    def health_check() -> SuccessResponse:
        return SuccessResponse(message="FoxProfile API is running")

    @app.get(f"{API_PREFIX}/info", tags=["health"])
    def info() -> dict:
        """Public, secret-free facts the web panel needs before logging in."""
        return {
            "name": "FoxProfile",
            "version": VERSION,
            "auth_required": bool(API_TOKEN),
            "headless": HEADLESS,
            "mcp_path": mcp_http.MCP_PATH,
        }

    @app.get("/", include_in_schema=False)
    def panel() -> FileResponse:
        return FileResponse(_PANEL, headers={"Cache-Control": "no-store"})

    @app.get("/guide", include_in_schema=False)
    def guide() -> FileResponse:
        # 静态文档页：四页签（API / MCP / WS / 验证码），无构建步骤。
        return FileResponse(_GUIDE, headers={"Cache-Control": "no-store"})

    @app.get("/assets/fonts/{name}", include_in_schema=False)
    def font(name: str) -> FileResponse:
        path = _FONT_FILES.get(name)
        if path is None:
            raise HTTPException(status_code=404)
        return FileResponse(
            path, media_type="font/ttf", headers={"Cache-Control": "public, max-age=604800"}
        )

    logger.info("FastAPI application created")
    return app
