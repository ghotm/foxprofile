"""Per-profile noVNC viewports: x11vnc plus a websockify bridge.

Every profile with ``novnc`` enabled gets its own x11vnc attached to its Xvfb
display and a websockify that turns WebSocket frames into RFB traffic. Both
listen on loopback only; the API's ``/p/<name>/vnc`` routes are the only way to
reach them. Ports are picked at launch time so several profiles can be watched
at once, and the per-profile token keeps one profile's view from opening
another's through the reverse proxy.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from typing import IO

from ...core.logging import get_logger

logger = get_logger("browser.novnc")

# How long a stopped process may take to exit before it is killed.
_STOP_GRACE = 2.0
# How long websockify must survive after Popen for its port to count as served.
_START_GRACE = 0.5
# How long x11vnc gets to bind its port before the launch is failed.
_VNC_LISTEN_TIMEOUT = 3.0
# Per-attempt connect timeout when probing / waiting for a loopback port.
_CONNECT_TIMEOUT = 0.25

# Ports handed out by free_port() but not yet released by stop(). Held under
# _port_lock so two concurrent launches cannot pick the same number.
_port_lock = threading.Lock()
_reserved_ports: set[int] = set()
# The last port handed out, so two back-to-back calls cannot return the same
# number after its socket has been released.
_last_port = 0


def _bind_a_port() -> int | None:
    """A port the kernel just handed out, or None when the stack refuses."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", 0))
        except OSError:
            return None
        return sock.getsockname()[1]


def _is_serving(port: int) -> bool:
    """Whether something already listens on loopback ``port``."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(_CONNECT_TIMEOUT)
        try:
            sock.connect(("127.0.0.1", port))
        except OSError:
            return False
        return True


def free_port() -> int:
    """Reserve and return a free loopback TCP port.

    The port stays reserved until ``stop`` releases it (or ``spawn`` fails),
    so concurrent profile launches cannot hand the same port to two helpers.
    """
    global _last_port
    with _port_lock:
        for _ in range(200):
            port = _bind_a_port()
            if port is None:
                continue
            if port == _last_port or port in _reserved_ports:
                continue
            # Re-confirm after the probe socket was released: another process
            # in this window would now show up as a listener.
            if _is_serving(port):
                continue
            _reserved_ports.add(port)
            _last_port = port
            return port
    raise RuntimeError("could not find a free loopback port")


def _release_ports(*ports: int) -> None:
    with _port_lock:
        for port in ports:
            _reserved_ports.discard(port)


def _require_port_unused(port: int) -> None:
    """Refuse to attach to a port somebody else already serves.

    Reusing it would show another profile's display (or another service) to
    this profile's viewers once the token check passes.
    """
    if _is_serving(port):
        raise RuntimeError(f"loopback port {port} is already in use; refusing to attach to it")


def _tail(log: IO[bytes] | None, lines: int = 20) -> str:
    """The last ``lines`` lines written to ``log``, for a startup error."""
    if log is None:
        return ""
    try:
        log.seek(0)
        text = log.read().decode("utf-8", "replace")
    except (OSError, ValueError):
        return ""
    return "\n".join(text.splitlines()[-lines:])


def build_vnc_command(
    display: str,
    vnc_port: int,
    web_port: int,
    resolution: str,
) -> tuple[list[str], list[str]]:
    """The x11vnc and websockify command lines for one display.

    ``resolution`` is accepted for symmetry with the Xvfb launch; x11vnc
    mirrors whatever size the display has, so it is not repeated here.
    """
    vnc = [
        "x11vnc",
        "-display",
        display,
        "-rfbport",
        str(vnc_port),
        "-localhost",
        "-forever",
        "-shared",
        "-nopw",
        "-quiet",
        "-noxdamage",
    ]
    ws = [
        "websockify",
        f"127.0.0.1:{web_port}",
        f"127.0.0.1:{vnc_port}",
    ]
    return vnc, ws


def parse_novnc_line(line: str) -> tuple[int, str] | None:
    """The ``(web_port, token)`` in a runner's ``NOVNC:<port>:<token>`` line."""
    if not line.startswith("NOVNC:"):
        return None
    parts = line.split(":", 2)
    if len(parts) != 3:
        return None
    raw_port, token = parts[1], parts[2]
    if not token:
        return None
    try:
        port = int(raw_port)
    except ValueError:
        return None
    if not 0 < port < 65536:
        return None
    return port, token


# websockify's console script runs under the interpreter, whose comm is
# "python3", not "websockify". The launcher's orphan cleanup only signals
# whitelisted comm names, so run the same script through a tiny wrapper that
# names the process "websockify" first.
_NAME_WRAPPER = (
    "import os, runpy, sys\n"
    "try:\n"
    "    import ctypes\n"
    "    ctypes.CDLL(None).prctl(15, sys.argv[1].encode(), 0, 0, 0)\n"
    "except Exception:\n"
    "    # Renaming is best effort (some sandboxes block prctl); the view must\n"
    "    # still work even though orphan cleanup cannot match its comm name.\n"
    "    pass\n"
    "script = sys.argv[2]\n"
    "sys.argv = [script, *sys.argv[3:]]\n"
    "if os.path.isfile(script):\n"
    "    runpy.run_path(script, run_name='__main__')\n"
    "else:\n"
    "    sys.argv[0] = 'websockify'\n"
    "    runpy.run_module('websockify', run_name='__main__')\n"
)


def _named_websockify(command: list[str]) -> list[str]:
    """Run the websockify console script with comm set to "websockify"."""
    script = shutil.which(command[0])
    if script is None:
        # Let Popen report the missing executable with its original name.
        return command
    return [sys.executable, "-c", _NAME_WRAPPER, "websockify", script, *command[1:]]


def _start_openbox(display: str) -> subprocess.Popen | None:
    """A window manager keeps dialogs where the page expects them.

    Without it the browser still draws, it just cannot move or stack windows,
    so a missing openbox is logged and the launch continues.
    """
    try:
        return subprocess.Popen(
            ["openbox"],
            env={**os.environ, "DISPLAY": display},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as e:
        logger.warning("Could not start openbox on %s: %s", display, e)
        return None


@dataclass(frozen=True)
class NovncHandles:
    """The helper processes and the ports clients must use."""

    vnc_proc: subprocess.Popen
    ws_proc: subprocess.Popen
    vnc_port: int
    web_port: int
    token: str
    wm_proc: subprocess.Popen | None = None
    # x11vnc's stderr goes here so a startup failure can quote it; closed by stop().
    vnc_log: IO[bytes] | None = None

    @property
    def pids(self) -> tuple[int, ...]:
        procs = (self.vnc_proc, self.ws_proc, self.wm_proc)
        return tuple(p.pid for p in procs if p is not None)


def _await_x11vnc(proc: subprocess.Popen, port: int, log: IO[bytes] | None) -> None:
    """Wait until x11vnc serves ``port``; raise, with its stderr tail, if it does not.

    Popen succeeding only means x11vnc was exec'd. A missing display, a port
    already bound (another profile's x11vnc, for instance) or a missing library
    makes it exit at once, and the runner must not advertise that endpoint.
    """
    deadline = time.monotonic() + _VNC_LISTEN_TIMEOUT
    while True:
        code = proc.poll()
        if code is not None:
            raise RuntimeError(f"x11vnc exited immediately (exit code {code}): {_tail(log)}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=_CONNECT_TIMEOUT):
                return
        except OSError:
            pass
        if time.monotonic() >= deadline:
            raise RuntimeError(f"x11vnc did not listen on loopback port {port}: {_tail(log)}")
        time.sleep(0.05)


def spawn(display: str, resolution: str) -> NovncHandles:
    """Start openbox, x11vnc and websockify for ``display`` on fresh ports.

    Both ports are reserved before launch and probed again right before the
    processes start; x11vnc is only accepted once it actually accepts a
    connection. Any failure tears down what was already started and releases
    the ports, so nothing is advertised without a served endpoint.
    """
    vnc_port, web_port = free_port(), free_port()
    started: list[subprocess.Popen] = []
    vnc_log: IO[bytes] | None = None
    try:
        _require_port_unused(vnc_port)
        _require_port_unused(web_port)
        vnc_cmd, ws_cmd = build_vnc_command(display, vnc_port, web_port, resolution)
        logger.info("Starting noVNC on display %s (web port %s)", display, web_port)
        # Kept open for the process lifetime: x11vnc writes here, and stop()
        # closes it. A context manager would close it before x11vnc exits.
        vnc_log = tempfile.TemporaryFile()  # noqa: SIM115
        vnc_proc = subprocess.Popen(
            vnc_cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=vnc_log,
        )
        started.append(vnc_proc)
        ws_proc = subprocess.Popen(
            _named_websockify(ws_cmd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        started.append(ws_proc)
        # Popen succeeding only means the wrapper started. A wrapper that dies
        # at once (missing package, blocked prctl, an occupied port) would leave
        # the runner advertising a noVNC endpoint nobody can connect to.
        try:
            exit_code = ws_proc.wait(timeout=_START_GRACE)
        except subprocess.TimeoutExpired:
            exit_code = None
        if exit_code is not None:
            raise RuntimeError(f"websockify exited immediately (exit code {exit_code})")
        _await_x11vnc(vnc_proc, vnc_port, vnc_log)
    except BaseException:
        for proc in reversed(started):
            _terminate(proc)
        if vnc_log is not None:
            vnc_log.close()
        _release_ports(vnc_port, web_port)
        raise
    return NovncHandles(
        vnc_proc=vnc_proc,
        ws_proc=ws_proc,
        vnc_port=vnc_port,
        web_port=web_port,
        token=secrets.token_urlsafe(24),
        wm_proc=_start_openbox(display),
        vnc_log=vnc_log,
    )


def _terminate(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        proc.terminate()
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=_STOP_GRACE)
        return
    with contextlib.suppress(ProcessLookupError):
        proc.kill()
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=_STOP_GRACE)


def stop(handles: NovncHandles) -> None:
    """Stop the helpers; websockify first so no RFB frame is left half-sent."""
    _terminate(handles.ws_proc)
    _terminate(handles.vnc_proc)
    if handles.wm_proc is not None:
        _terminate(handles.wm_proc)
    if handles.vnc_log is not None:
        with contextlib.suppress(OSError):
            handles.vnc_log.close()
    _release_ports(handles.vnc_port, handles.web_port)
