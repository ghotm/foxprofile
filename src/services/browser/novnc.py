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
from dataclasses import dataclass

from ...core.logging import get_logger

logger = get_logger("browser.novnc")

# How long a stopped process may take to exit before it is killed.
_STOP_GRACE = 2.0
# How long websockify must survive after Popen for its port to count as served.
_START_GRACE = 0.5

# The last port handed out, so two back-to-back calls cannot return the same
# number after its socket has been released.
_last_port = 0


def free_port() -> int:
    """A free loopback TCP port, released again before it is returned."""
    global _last_port
    port = _last_port
    for _ in range(20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        if port != _last_port:
            break
    _last_port = port
    return port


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

    @property
    def pids(self) -> tuple[int, ...]:
        procs = (self.vnc_proc, self.ws_proc, self.wm_proc)
        return tuple(p.pid for p in procs if p is not None)


def spawn(display: str, resolution: str) -> NovncHandles:
    """Start openbox, x11vnc and websockify for ``display`` on fresh ports."""
    vnc_port, web_port = free_port(), free_port()
    vnc_cmd, ws_cmd = build_vnc_command(display, vnc_port, web_port, resolution)
    logger.info("Starting noVNC on display %s (web port %s)", display, web_port)
    vnc_proc = subprocess.Popen(
        vnc_cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        ws_proc = subprocess.Popen(
            _named_websockify(ws_cmd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        _terminate(vnc_proc)
        raise
    # Popen succeeding only means the wrapper started. A wrapper that dies at
    # once (missing package, blocked prctl, an occupied port) would leave the
    # runner advertising a noVNC endpoint nobody can connect to.
    try:
        exit_code = ws_proc.wait(timeout=_START_GRACE)
    except subprocess.TimeoutExpired:
        exit_code = None
    except Exception:
        _terminate(vnc_proc)
        raise
    if exit_code is not None:
        _terminate(vnc_proc)
        raise RuntimeError(f"websockify exited immediately (exit code {exit_code})")
    return NovncHandles(
        vnc_proc=vnc_proc,
        ws_proc=ws_proc,
        vnc_port=vnc_port,
        web_port=web_port,
        token=secrets.token_urlsafe(24),
        wm_proc=_start_openbox(display),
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
