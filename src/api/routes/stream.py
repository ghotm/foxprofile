"""Per-profile noVNC: the vendored page, its assets and the websockify proxy.

These routes sit on the root path, outside ``/api/v1``, because noVNC builds
its WebSocket URL from the page's own location. They do not use the bearer
dependency: a browser opening a new tab cannot add an Authorization header, so
the API token travels in the ``token`` query instead. Wrong tokens are refused
before the WebSocket handshake (401), and the profile's own token protects its
websockify from another profile's viewers.

The agent-facing Playwright WebSocket on the gatekeeper listens on a different
port and only owns ``/p/<name>``; these routes never shadow it.
"""

from __future__ import annotations

import asyncio
import contextlib
import pathlib
import secrets
from urllib.parse import quote

import aiohttp
from fastapi import APIRouter, Depends, HTTPException, WebSocket
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse

from ...core.config import API_TOKEN
from ..dependencies import get_browser_launcher, get_profile_manager
from ..helpers import require_camoufox_engine

router = APIRouter(tags=["stream"])

_NOVNC_DIR = pathlib.Path(__file__).resolve().parents[2] / "web" / "vendor" / "novnc"
_PAGE = _NOVNC_DIR / "vnc.html"

# noVNC appends this to the page origin; the token is injected here so it never
# has to be typed into the connect panel (and the panel only knows the API one).
_INJECT = """
<base href="{base}">
<script>
(function () {{
  var params = new URLSearchParams(location.search);
  if (!params.has("path")) params.set("path", "{ws_path}");
  if (!params.has("autoconnect")) params.set("autoconnect", "1");
  if (!params.has("resize")) params.set("resize", "scale");
  history.replaceState(null, "", location.pathname + "?" + params.toString());
}})();
</script>
"""


def _token_matches(presented: str, expected: str) -> bool:
    """Constant-time token check that tolerates non-ASCII query values."""
    if not expected:
        return True
    try:
        return secrets.compare_digest(presented.encode("utf-8"), expected.encode("utf-8"))
    except (UnicodeError, TypeError):
        return False


async def _deny(websocket: WebSocket, status_code: int, message: str) -> None:
    """Refuse before the handshake so the client sees an HTTP status."""
    try:
        await websocket.send_denial_response(PlainTextResponse(message, status_code=status_code))
    except RuntimeError:
        await websocket.close(code=1008, reason=message)


def _page_html(name: str, novnc_token: str) -> str:
    html = _PAGE.read_text(encoding="utf-8")
    base = f"/p/{quote(name, safe='')}/vnc/"
    ws_path = f"p/{quote(name, safe='')}/vnc/websockify?token={quote(novnc_token, safe='')}"
    return html.replace("<head>", "<head>" + _INJECT.format(base=base, ws_path=ws_path), 1)


@router.get("/p/{name}/vnc", include_in_schema=False)
def vnc_page(
    name: str,
    token: str = "",
    pm=Depends(get_profile_manager),
    bl=Depends(get_browser_launcher),
) -> HTMLResponse:
    """Serve noVNC for a running profile, authenticated by the API token."""
    if not _token_matches(token, API_TOKEN):
        raise HTTPException(status_code=401, detail="Missing or invalid noVNC token")
    require_camoufox_engine(name, pm, "noVNC")
    endpoint = bl.novnc_endpoint(name)
    if endpoint is None:
        raise HTTPException(status_code=404, detail=f"noVNC is not available for '{name}'")
    return HTMLResponse(
        _page_html(name, endpoint[1]),
        headers={"Cache-Control": "no-store"},
    )


@router.get("/p/{name}/vnc/{path:path}", include_in_schema=False)
def vnc_asset(name: str, path: str, bl=Depends(get_browser_launcher)) -> FileResponse:
    """Serve the vendored noVNC assets (app/, core/, vendor/)."""
    if bl.novnc_endpoint(name) is None:
        raise HTTPException(status_code=404, detail=f"noVNC is not available for '{name}'")
    root = _NOVNC_DIR.resolve()
    target = (root / path).resolve()
    if target != root and root not in target.parents:
        raise HTTPException(status_code=404)
    if not target.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(
        target,
        headers={"Cache-Control": "public, max-age=604800"},
    )


@router.websocket("/p/{name}/vnc/websockify")
async def vnc_websockify(websocket: WebSocket, name: str, token: str = "") -> None:
    """Relay a noVNC WebSocket to the profile's loopback websockify."""
    container = websocket.app.state.container
    bl = container.browser_launcher
    endpoint = bl.novnc_endpoint(name)
    if endpoint is not None and not _token_matches(token, endpoint[1]):
        # Reject before the handshake so the client sees an HTTP 401, not a
        # WebSocket close that browsers report as a generic failure. Servers
        # without the denial-response extension still refuse the connection.
        await _deny(websocket, 401, "Missing or invalid noVNC token")
        return
    # The token is verified when there is one to verify: a Chrome profile never
    # registers an endpoint. Check the engine before the generic close.
    try:
        require_camoufox_engine(name, container.profile_manager, "noVNC")
    except HTTPException as e:
        await _deny(websocket, e.status_code, str(e.detail))
        return
    if endpoint is None:
        await websocket.close(code=1011, reason="noVNC is not available")
        return
    port = endpoint[0]

    await websocket.accept()
    # A viewer staring at the screen counts as activity; the idle reaper must
    # not stop the profile under them. The finally below also covers the early
    # returns (upstream unavailable) once the connection was accepted.
    activity = container.activity
    activity.viewer_join(name)
    try:
        async with aiohttp.ClientSession() as session:
            try:
                # heartbeat: a vanished client (NAT timeout, network drop) never
                # sends FIN; without pings the pumps below would block forever and
                # pin the session and upstream connection until restart.
                upstream = await session.ws_connect(
                    f"ws://127.0.0.1:{port}/", max_msg_size=0, heartbeat=30
                )
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
                await websocket.close(code=1011, reason="noVNC server unavailable")
                return
            try:
                await _bridge(websocket, upstream)
            finally:
                with contextlib.suppress(Exception):
                    await upstream.close()
    finally:
        activity.viewer_leave(name)


async def _bridge(websocket: WebSocket, upstream: aiohttp.ClientWebSocketResponse) -> None:
    """Pump bytes both ways; RFB is binary and is never inspected."""
    to_upstream = asyncio.create_task(_pump_client(websocket, upstream))
    to_client = asyncio.create_task(_pump_upstream(upstream, websocket))
    try:
        await asyncio.wait({to_upstream, to_client}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in (to_upstream, to_client):
            if not task.done():
                task.cancel()
        await asyncio.gather(to_upstream, to_client, return_exceptions=True)


async def _pump_client(websocket: WebSocket, upstream: aiohttp.ClientWebSocketResponse) -> None:
    with contextlib.suppress(Exception):
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return
            data = message.get("bytes")
            if data is not None:
                await upstream.send_bytes(data)
                continue
            text = message.get("text")
            if text is not None:
                await upstream.send_str(text)


async def _pump_upstream(upstream: aiohttp.ClientWebSocketResponse, websocket: WebSocket) -> None:
    with contextlib.suppress(Exception):
        async for message in upstream:
            if message.type is aiohttp.WSMsgType.BINARY:
                await websocket.send_bytes(message.data)
            elif message.type is aiohttp.WSMsgType.TEXT:
                await websocket.send_text(message.data)
            else:
                return
    with contextlib.suppress(Exception):
        await websocket.close()
