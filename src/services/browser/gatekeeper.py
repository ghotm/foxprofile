"""Single-port WebSocket gatekeeper for shared browser profiles.

Every profile's Playwright server has its own port, but only one port is
published. The gatekeeper maps ``/p/<profile>?token=<api token>`` to the
profile's internal endpoint and relays frames both ways. While an external
client is attached the profile counts as locked; the REST API uses that to
refuse shared actions.

The first client frame is ``initialize``; Playwright answers it with
``__create__`` events for the already-running Browser and its contexts. Those
events are the only way to learn which guid is the browser (creating a context
on it must be rejected), so client frames other than ``initialize`` wait for
that window before they are classified. The window is bounded so a broken
upstream cannot hold a client forever.

Binary frames are relayed untouched: a later noVNC reverse proxy uses the same
port and never speaks JSON.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
from typing import TYPE_CHECKING, Any

import aiohttp
from aiohttp import WSCloseCode, web

from ...core.logging import get_logger
from .ws_protocol import Decision, GuidRegistry, decide

if TYPE_CHECKING:
    from .idle import ActivityTracker

logger = get_logger("browser.gatekeeper")

# A working browser server answers initialize immediately; a hung one must not
# keep the first non-initialize frame hanging.
_INIT_TIMEOUT = 10.0
# A close handshake with a wedged client must not block the other clients.
_CLOSE_TIMEOUT = 2.0
_INITIALIZE = "initialize"


def _decode(data: str) -> dict[str, Any] | None:
    """The JSON object in a text frame, or None when it is not one."""
    try:
        value = json.loads(data)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _method_of(message: dict[str, Any]) -> str | None:
    value = message.get("method")
    return value if isinstance(value, str) else None


def _dict_field(message: dict[str, Any], key: str) -> dict[str, Any] | None:
    value = message.get(key)
    return value if isinstance(value, dict) else None


class Gatekeeper:
    """Route public WebSocket paths to per-profile Playwright servers."""

    def __init__(self, public_token: str, tracker: ActivityTracker | None = None) -> None:
        self._public_token = public_token
        # Optional so tests and standalone launchers keep working without one.
        self._tracker = tracker
        self._upstreams: dict[str, str] = {}
        self._clients: dict[str, set[web.WebSocketResponse]] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        self._runner: web.AppRunner | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._bound_port = 0
        self._stopping = False

    # -- registration -----------------------------------------------------

    def register(self, name: str, ws_url: str) -> None:
        """Expose a running profile's internal WebSocket endpoint."""
        self._upstreams[name] = ws_url
        logger.info("Registered profile %s for WebSocket access", name)

    def unregister(self, name: str) -> None:
        """Stop routing a profile and drop every client attached to it."""
        self._upstreams.pop(name, None)
        logger.info("Unregistered profile %s from WebSocket access", name)
        self._dispatch(self._close_clients(name, reason="profile stopped"))

    def is_locked(self, name: str) -> bool:
        """True while an external client is attached to the profile."""
        return self.external_count(name) > 0

    def has_upstream(self, name: str) -> bool:
        """True while the profile is exposed through this gatekeeper."""
        return name in self._upstreams

    def external_count(self, name: str) -> int:
        return len(self._clients.get(name, ()))

    def _touch(self, name: str) -> None:
        """Record client activity for the idle reaper (no-op without a tracker)."""
        if self._tracker is not None:
            self._tracker.touch(name)

    # -- server lifecycle -------------------------------------------------

    async def start(self, host: str, port: int) -> None:
        """Listen on ``host:port``; port 0 picks a free one (tests)."""
        if self._runner is not None:
            return
        runner = web.AppRunner(self.build_app(), access_log=None)
        await runner.setup()
        site = web.TCPSite(runner, host, port)
        await site.start()
        self._runner = runner
        self._loop = asyncio.get_running_loop()
        server = site._server
        if server is not None and server.sockets:
            self._bound_port = server.sockets[0].getsockname()[1]
        else:
            self._bound_port = port
        logger.info("WebSocket gatekeeper listening on %s:%s", host, self._bound_port)

    @property
    def bound_port(self) -> int:
        """The port actually bound by ``start`` (useful with port 0)."""
        return self._bound_port

    async def stop(self) -> None:
        """Close clients, cancel relays, and release the listening socket."""
        self._stopping = True
        try:
            await self._close_clients(None, reason="gatekeeper stopping")
            tasks = [task for task in self._tasks if task is not asyncio.current_task()]
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            if self._runner is not None:
                await self._runner.cleanup()
        finally:
            self._runner = None
            self._loop = None
            self._bound_port = 0
            self._tasks.clear()
            self._clients.clear()
            self._upstreams.clear()
            self._stopping = False
            logger.info("WebSocket gatekeeper stopped")

    def build_app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/p/{name}", self._handle_public)
        return app

    # -- request handling -------------------------------------------------

    def _token_ok(self, token: str) -> bool:
        if not self._public_token:
            return True
        # compare_digest rejects non-ASCII str operands; bytes keep a malformed
        # query string an authentication failure instead of a 500.
        return secrets.compare_digest(token.encode("utf-8"), self._public_token.encode("utf-8"))

    async def _handle_public(self, request: web.Request) -> web.StreamResponse:
        name = request.match_info["name"]
        if not self._token_ok(request.query.get("token", "")):
            return web.Response(status=401, text="Missing or invalid WS token")
        ws_url = self._upstreams.get(name)
        if ws_url is None:
            return web.Response(status=404, text=f"Profile '{name}' is not exposed over WebSocket")

        ws = web.WebSocketResponse(max_msg_size=0)
        await ws.prepare(request)
        task = asyncio.current_task()
        if task is not None:
            self._track(task)
        self._clients.setdefault(name, set()).add(ws)
        logger.info("Client attached to profile %s (%d attached)", name, self.external_count(name))
        try:
            await self._proxy(name, ws_url, ws)
        finally:
            clients = self._clients.get(name)
            if clients is not None:
                clients.discard(ws)
                if not clients:
                    self._clients.pop(name, None)
                    # Start the idle clock when the last client leaves.
                    self._touch(name)
            if task is not None:
                self._tasks.discard(task)
            logger.info(
                "Client detached from profile %s (%d attached)", name, self.external_count(name)
            )
        return ws

    async def _proxy(self, name: str, ws_url: str, ws: web.WebSocketResponse) -> None:
        async with aiohttp.ClientSession() as session:
            try:
                upstream = await session.ws_connect(ws_url, max_msg_size=0)
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
                logger.warning("Profile %s: cannot reach the browser server: %s", name, e)
                await self._safe_close(ws, WSCloseCode.INTERNAL_ERROR, "browser server unavailable")
                return
            try:
                await self._bridge(name, ws, upstream)
            finally:
                with contextlib.suppress(Exception):
                    await upstream.close()

    async def _bridge(
        self,
        name: str,
        ws: web.WebSocketResponse,
        upstream: aiohttp.ClientWebSocketResponse,
    ) -> None:
        registry = GuidRegistry()
        # Set when the upstream announces its Browser; before that the guard
        # rules have no guids to work with, so only initialize is relayed.
        ready = asyncio.Event()
        upstream_task = asyncio.create_task(
            self._pump_upstream(name, ws, upstream, registry, ready)
        )
        client_task = asyncio.create_task(self._pump_client(name, ws, upstream, registry, ready))
        self._track(upstream_task)
        self._track(client_task)
        try:
            await asyncio.wait({upstream_task, client_task}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (upstream_task, client_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(upstream_task, client_task, return_exceptions=True)
            self._tasks.discard(upstream_task)
            self._tasks.discard(client_task)

    async def _pump_upstream(
        self,
        name: str,
        ws: web.WebSocketResponse,
        upstream: aiohttp.ClientWebSocketResponse,
        registry: GuidRegistry,
        ready: asyncio.Event,
    ) -> None:
        upstream_closed = False
        try:
            # Read explicitly: aiohttp's ``__anext__`` turns CLOSE/CLOSING/
            # CLOSED into StopAsyncIteration, so an ``async for`` would end the
            # loop without ever showing the close frame and the detach below
            # would be skipped.
            while True:
                message = await upstream.receive()
                if message.type is web.WSMsgType.TEXT:
                    frame = _decode(message.data)
                    if frame is not None:
                        self._learn(registry, frame)
                        if self._is_browser_create(frame):
                            ready.set()
                    if not await self._send_text(ws, message.data):
                        return
                elif message.type is web.WSMsgType.BINARY:
                    if not await self._send_bytes(ws, message.data):
                        return
                elif message.type in (
                    web.WSMsgType.CLOSE,
                    web.WSMsgType.CLOSING,
                    web.WSMsgType.CLOSED,
                    web.WSMsgType.ERROR,
                ):
                    upstream_closed = True
                    return
        except asyncio.CancelledError:
            raise
        except Exception as e:  # a dead socket must not escape the handler
            upstream_closed = True
            logger.debug("Profile %s: upstream read failed: %s", name, e)
        finally:
            ready.set()
            if upstream_closed and not self._stopping:
                logger.info("Profile %s: browser server disconnected; detaching clients", name)
                await self._close_clients(name, reason="browser server disconnected")

    async def _pump_client(
        self,
        name: str,
        ws: web.WebSocketResponse,
        upstream: aiohttp.ClientWebSocketResponse,
        registry: GuidRegistry,
        ready: asyncio.Event,
    ) -> None:
        try:
            async for message in ws:
                if message.type is web.WSMsgType.TEXT:
                    frame = _decode(message.data)
                    if frame is not None:
                        if not ready.is_set() and _method_of(frame) != _INITIALIZE:
                            try:
                                await asyncio.wait_for(ready.wait(), _INIT_TIMEOUT)
                            except asyncio.TimeoutError:
                                logger.warning(
                                    "Profile %s: browser server did not initialize within %ss",
                                    name,
                                    _INIT_TIMEOUT,
                                )
                                await self._safe_close(
                                    ws,
                                    WSCloseCode.INTERNAL_ERROR,
                                    "browser server did not initialize",
                                )
                                return
                        decision = decide(frame, registry)
                        if decision.kind == "reject":
                            if not await self._reply_error(ws, frame.get("id"), decision):
                                return
                            continue
                        if decision.kind == "forge_success":
                            await self._reply_success(ws, frame.get("id"), decision)
                            await self._safe_close(ws, WSCloseCode.OK, "browser.close intercepted")
                            return
                    if not await self._send_text(upstream, message.data):
                        return
                    self._touch(name)
                elif message.type is web.WSMsgType.BINARY:
                    if not await self._send_bytes(upstream, message.data):
                        return
                    self._touch(name)
                elif message.type in (
                    web.WSMsgType.CLOSE,
                    web.WSMsgType.CLOSING,
                    web.WSMsgType.CLOSED,
                    web.WSMsgType.ERROR,
                ):
                    return
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug("Profile %s: downstream read failed: %s", name, e)

    # -- protocol learning ------------------------------------------------

    @staticmethod
    def _is_browser_create(frame: dict[str, Any]) -> bool:
        params = _dict_field(frame, "params")
        return (
            frame.get("method") == "__create__"
            and params is not None
            and params.get("type") == "Browser"
        )

    def _learn(self, registry: GuidRegistry, frame: dict[str, Any]) -> None:
        """Teach the registry the guids announced by a relayed upstream frame.

        Playwright puts the new object's guid in ``params.guid`` while the
        frame's top-level guid is its parent, so ``observe`` is fed a
        normalized message. Responses also mention objects (the browser in a
        launch result, contexts in a list) and those guids are learned too.
        """
        method = frame.get("method")
        if method == "__create__":
            params = _dict_field(frame, "params")
            type_name = params.get("type") if params is not None else None
            guid = params.get("guid") if params is not None else None
            if not isinstance(guid, str) or not guid:
                guid = frame.get("guid")
            if isinstance(guid, str) and guid and isinstance(type_name, str):
                registry.observe(
                    {"guid": guid, "method": "__create__", "params": {"type": type_name}}
                )
            return
        if method == "__dispose__":
            registry.observe(frame)
            return
        result = _dict_field(frame, "result")
        if result is not None:
            self._learn_result(registry, result)

    def _learn_result(self, registry: GuidRegistry, result: dict[str, Any]) -> None:
        browser = result.get("browser")
        if isinstance(browser, dict):
            guid = browser.get("guid")
            if isinstance(guid, str):
                registry.set_browser(guid)
        self._learn_object(registry, result.get("context"), "BrowserContext")
        self._learn_object(registry, result.get("page"), "Page")
        contexts = result.get("contexts")
        if isinstance(contexts, list):
            for context in contexts:
                self._learn_object(registry, context, "BrowserContext")

    @staticmethod
    def _learn_object(registry: GuidRegistry, value: Any, type_name: str) -> None:
        guid = value.get("guid") if isinstance(value, dict) else None
        if isinstance(guid, str) and guid:
            registry.observe({"guid": guid, "method": "__create__", "params": {"type": type_name}})

    # -- frame helpers ----------------------------------------------------

    async def _reply_error(
        self,
        ws: web.WebSocketResponse,
        frame_id: Any,
        decision: Decision,
    ) -> bool:
        # Playwright's ErrorPayload requires stack as well as message/name;
        # without it the Python client raises KeyError while parsing the frame.
        payload = {
            "id": frame_id,
            "error": {
                "error": {"message": decision.message, "name": decision.error_name, "stack": ""}
            },
        }
        try:
            await ws.send_json(payload)
            return True
        except (ConnectionResetError, RuntimeError, aiohttp.ClientError):
            return False

    async def _reply_success(
        self,
        ws: web.WebSocketResponse,
        frame_id: Any,
        decision: Decision,
    ) -> bool:
        payload = {"id": frame_id, "result": dict(decision.forged_result or {})}
        try:
            await ws.send_json(payload)
            return True
        except (ConnectionResetError, RuntimeError, aiohttp.ClientError):
            return False

    @staticmethod
    async def _send_text(target: Any, data: str) -> bool:
        if target.closed:
            return False
        try:
            await target.send_str(data)
            return True
        except (ConnectionResetError, RuntimeError, aiohttp.ClientError):
            return False

    @staticmethod
    async def _send_bytes(target: Any, data: bytes) -> bool:
        if target.closed:
            return False
        try:
            await target.send_bytes(data)
            return True
        except (ConnectionResetError, RuntimeError, aiohttp.ClientError):
            return False

    @staticmethod
    async def _safe_close(target: Any, code: int, message: str) -> None:
        """Close a socket without letting a stuck peer stall the caller."""
        try:
            if target.closed:
                return
            await asyncio.wait_for(
                target.close(code=code, message=message.encode()),
                timeout=_CLOSE_TIMEOUT,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    # -- client bookkeeping -----------------------------------------------

    async def _close_clients(self, name: str | None, reason: str) -> None:
        if name is None:
            clients = [ws for group in self._clients.values() for ws in list(group)]
        else:
            clients = list(self._clients.get(name, ()))
        if not clients:
            return
        await asyncio.gather(
            *(self._safe_close(ws, WSCloseCode.GOING_AWAY, reason) for ws in clients),
            return_exceptions=True,
        )

    def _track(self, task: asyncio.Task[Any]) -> None:
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _dispatch(self, coro: Any) -> None:
        """Run a close helper from the loop thread or from another thread."""
        try:
            loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None:
            self._track(loop.create_task(coro))
            return
        if self._loop is not None and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(coro, self._loop)
            return
        coro.close()
        logger.debug("No event loop is running; downstream clients were left to time out")
