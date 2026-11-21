"""Spawn a shared persistent Camoufox browser server through Playwright's node driver.

The runner builds launch options with camoufox's ``launch_options()`` and
camelizes them here (camoufox's own ``camel_case()`` would turn
``_sharedBrowser`` into ``_sharedbrowser``), then passes them to
``launch_server.js`` over stdin as one line of base64 JSON: argv belongs to
the driver path, and a long payload would risk the OS argument limits.
"""

import asyncio
import base64
import contextlib
import json
import pathlib
import sys
from collections import deque
from collections.abc import Callable
from typing import Any

from ...core.logging import get_logger

logger = get_logger("browser.ws_launch")

_SCRIPT = str(pathlib.Path(__file__).with_name("launch_server.js"))
_WS_PREFIX = "Websocket endpoint: "
# Seconds the node side gets to close the browser after stdin is closed.
_STOP_TIMEOUT = 5.0
# Post-handshake output lines kept for diagnosing a stop that had to terminate.
_TAIL_LINES = 20


class WsLaunchError(RuntimeError):
    """The node launch server failed, or exited before reporting its endpoint."""


def _safe_print(message: str) -> None:
    try:
        print(message, flush=True)
    except UnicodeEncodeError:
        fallback = (message + "\n").encode("utf-8", errors="replace")
        sys.stdout.buffer.write(fallback)
        sys.stdout.flush()


def camelize_options(options: dict[str, Any]) -> dict[str, Any]:
    """snake_case -> camelCase, but keys that start with an underscore stay as-is."""
    out: dict[str, Any] = {}
    for key, value in options.items():
        if key.startswith("_"):
            out[key] = value
            continue
        head, *rest = key.split("_")
        out[head + "".join(part[:1].upper() + part[1:] for part in rest if part)] = value
    return out


def build_server_options(base: dict[str, Any], profile_dir: Any, display: str) -> dict[str, Any]:
    """Launch options for the shared persistent launch server.

    ``humanize`` is dropped: it is a Camoufox injector step (Humanize.attach),
    not a Playwright launch flag, and the runner attaches it itself.
    """
    options = camelize_options(dict(base))
    options.pop("humanize", None)
    env = dict(options.get("env") or {})
    env["DISPLAY"] = display
    options["env"] = env
    options["_userDataDir"] = str(profile_dir)
    options["_sharedBrowser"] = True
    return options


def parse_ws_line(line: str) -> str | None:
    """The WebSocket URL from a ``Websocket endpoint: <url>`` line, else None."""
    if not line.startswith(_WS_PREFIX):
        return None
    return line[len(_WS_PREFIX) :].strip() or None


def _driver_paths() -> tuple[str, str]:
    """(node executable, playwright driver package directory)."""
    from playwright._impl._driver import compute_driver_executable

    result = compute_driver_executable()
    if isinstance(result, (tuple, list)):
        # Playwright 1.62+ returns (node, cli.js).
        node, cli = result
        return str(node), str(pathlib.Path(cli).parent)
    # Older releases returned just the node binary inside the driver directory.
    node = str(result)
    return node, str(pathlib.Path(node).parent / "package")


def node_executable() -> str:
    """The node binary bundled with the installed playwright package."""
    return _driver_paths()[0]


class WsServer:
    """A running node launch server and the endpoint it announced."""

    def __init__(self, proc: asyncio.subprocess.Process, ws_url: str, port: int) -> None:
        self.proc = proc
        self.ws_url = ws_url
        self.port = port
        self._tail: deque[str] = deque(maxlen=_TAIL_LINES)
        self._drain: asyncio.Task | None = None

    @property
    def tail(self) -> list[str]:
        """The last lines the node side wrote, for diagnosing a failed stop."""
        return list(self._tail)

    def _start_drain(self) -> None:
        """Keep stdout drained: a full pipe would block the node side on its next write.

        Browser output never reaches this pipe (the driver collects it), but the
        node process itself can still log errors and GLib warnings to stderr,
        which is merged into stdout.
        """
        if self.proc.stdout is not None:
            self._drain = asyncio.create_task(self._drain_output())

    async def _drain_output(self) -> None:
        try:
            while True:
                raw = await self.proc.stdout.readline()
                if not raw:
                    return
                line = raw.decode("utf-8", errors="replace").rstrip()
                if line:
                    self._tail.append(line[:400])
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug("Launch server output drain error: %s", e)

    async def _finish_drain(self) -> None:
        task, self._drain = self._drain, None
        if task is None:
            return
        try:
            await asyncio.wait_for(task, timeout=_STOP_TIMEOUT)
        except asyncio.CancelledError:
            task.cancel()
            with contextlib.suppress(BaseException):
                await task
            raise
        except Exception:
            task.cancel()
            with contextlib.suppress(BaseException):
                await task

    def _tail_text(self) -> str:
        return " | ".join(self._tail) if self._tail else "none"

    async def stop(self) -> None:
        """Close stdin (the node side shuts down on EOF), terminate on timeout."""
        if self.proc.returncode is not None:
            await self._finish_drain()
            return
        if self.proc.stdin is not None:
            with contextlib.suppress(Exception):
                self.proc.stdin.close()
        try:
            await asyncio.wait_for(self.proc.wait(), timeout=_STOP_TIMEOUT)
        except asyncio.TimeoutError:
            logger.warning(
                "Launch server on port %s did not stop; terminating (last output: %s)",
                self.port,
                self._tail_text(),
            )
            with contextlib.suppress(ProcessLookupError):
                self.proc.terminate()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.proc.wait(), timeout=_STOP_TIMEOUT)
        await self._finish_drain()
        logger.info("Launch server stopped (port %s)", self.port)


async def _abort(proc: asyncio.subprocess.Process) -> None:
    """Best-effort cleanup of a launch server that never became usable."""
    if proc.stdin is not None:
        with contextlib.suppress(Exception):
            proc.stdin.close()
    if proc.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        proc.terminate()
    with contextlib.suppress(Exception):
        await asyncio.wait_for(proc.wait(), timeout=_STOP_TIMEOUT)


async def spawn_server(
    profile_name: str,
    options: dict[str, Any],
    log: Callable[[str], None],
    timeout: float = 120,
) -> WsServer:
    """Start the node launch server and wait until it reports its endpoint.

    ``WS:<port>`` is forwarded on this process's stdout, the runner protocol
    the launcher monitors; every other line goes to ``log``.
    """
    node, package = _driver_paths()
    proc = await asyncio.create_subprocess_exec(
        node,
        _SCRIPT,
        package,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    if proc.stdin is None or proc.stdout is None:
        await _abort(proc)
        raise WsLaunchError(f"[{profile_name}] could not open the launch server's pipes")
    payload = base64.b64encode(json.dumps(options).encode()).decode()
    proc.stdin.write((payload + "\n").encode())
    await proc.stdin.drain()

    port: int | None = None
    ws_url: str | None = None

    def ready() -> WsServer:
        assert ws_url is not None and port is not None
        server = WsServer(proc, ws_url, port)
        server._start_drain()
        return server

    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    try:
        while True:
            # One overall deadline: startup warnings must not reset the clock.
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise WsLaunchError(
                    f"[{profile_name}] launch server reported no endpoint within {timeout}s"
                )
            try:
                raw = await asyncio.wait_for(proc.stdout.readline(), timeout=remaining)
            except asyncio.TimeoutError as e:
                raise WsLaunchError(
                    f"[{profile_name}] launch server reported no endpoint within {timeout}s"
                ) from e
            if not raw:
                raise WsLaunchError(
                    f"[{profile_name}] launch server exited before reporting an endpoint"
                )
            msg = raw.decode("utf-8", errors="replace").strip()
            if not msg:
                continue
            if msg.startswith("WS:"):
                try:
                    port = int(msg.removeprefix("WS:"))
                except ValueError:
                    log(f"[{profile_name}] {msg}")
                else:
                    _safe_print(f"WS:{port}")
                if port is not None and ws_url is not None:
                    return ready()
                continue
            url = parse_ws_line(msg)
            if url:
                ws_url = url
                if port is not None:
                    return ready()
                continue
            if msg.startswith("LAUNCH_FAILED:"):
                raise WsLaunchError(f"[{profile_name}] {msg}")
            log(f"[{profile_name}] {msg}")
    except BaseException:
        await _abort(proc)
        raise
