"""noVNC: dynamic ports, command lines, runner gate, reverse proxy and cleanup."""

import asyncio
import json
import os
import pathlib
import socket
import subprocess
import sys
import threading
import time

import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketDenialResponse

from src.models.profile import Profile
from src.services.browser import display, novnc, runner
from src.services.browser.novnc import build_vnc_command, free_port, parse_novnc_line


def test_free_port_allocates_two_different_ports():
    first = free_port()
    second = free_port()

    assert 0 < first < 65536
    assert 0 < second < 65536
    assert first != second


def test_free_port_is_thread_safe():
    ports: list[int] = []
    lock = threading.Lock()

    def worker():
        port = free_port()
        with lock:
            ports.append(port)

    threads = [threading.Thread(target=worker) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(ports) == 20
    assert len(set(ports)) == 20
    novnc._release_ports(*ports)


def test_build_commands_use_the_given_ports():
    vnc, ws = build_vnc_command(
        display=":99", vnc_port=5901, web_port=6081, resolution="1280x800x24"
    )

    assert vnc[:3] == ["x11vnc", "-display", ":99"]
    assert ws[0] == "websockify"
    # websockify takes source and target as one argument each: "HOST:PORT".
    assert any("6081" in arg for arg in ws)
    assert "127.0.0.1:5901" in ws


def test_name_wrapper_continues_when_prctl_is_unavailable(tmp_path):
    # A sandbox can fail prctl even though the platform is Linux. Naming the
    # process is best effort: websockify itself must still start.
    (tmp_path / "ctypes.py").write_text(
        "def CDLL(*args, **kwargs):\n    raise RuntimeError('seccomp blocked prctl')\n"
    )
    script = tmp_path / "websockify"
    script.write_text("import sys\nopen(sys.argv[1], 'w').write('ran')\n")
    marker = tmp_path / "marker"

    result = subprocess.run(
        [sys.executable, "-c", novnc._NAME_WRAPPER, "websockify", str(script), str(marker)],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(tmp_path)},
    )

    assert result.returncode == 0, result.stderr
    assert marker.read_text() == "ran"


class _FakeProc:
    def __init__(self, code):
        self.code = code
        self.terminated = False

    def poll(self):
        return self.code

    def wait(self, timeout=None):
        if self.code is None:
            raise subprocess.TimeoutExpired(cmd="fake", timeout=timeout or 0)
        return self.code

    def terminate(self):
        self.terminated = True
        self.code = -15

    def kill(self):
        self.terminated = True
        self.code = -9


def test_spawn_rejects_a_websockify_that_exits_immediately(monkeypatch):
    procs = []
    vnc_proc = _FakeProc(None)
    ws_proc = _FakeProc(7)

    def fake_popen(_command, **_kwargs):
        proc = vnc_proc if not procs else ws_proc
        procs.append(proc)
        return proc

    monkeypatch.setattr(novnc.subprocess, "Popen", fake_popen)

    with pytest.raises(RuntimeError, match="exit code 7"):
        novnc.spawn(":99", "1280x800x24")

    assert vnc_proc.terminated


def test_spawn_refuses_a_port_someone_else_is_serving(monkeypatch):
    # The port may be another profile's x11vnc. Reusing it would show that
    # profile's screen to this profile's viewers once the token check passes.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        port = occupied.getsockname()[1]
        monkeypatch.setattr(novnc, "free_port", lambda: port)

        def explode(*_args, **_kwargs):
            raise AssertionError("spawn must not start helpers on an occupied port")

        monkeypatch.setattr(novnc.subprocess, "Popen", explode)

        with pytest.raises(RuntimeError, match="already in use"):
            novnc.spawn(":99", "1280x800x24")


def test_spawn_rejects_an_x11vnc_that_exits_immediately(monkeypatch):
    real_popen = subprocess.Popen
    procs = []

    def recording_popen(command, **kwargs):
        proc = real_popen(command, **kwargs)
        procs.append(proc)
        return proc

    vnc_cmd = [
        sys.executable,
        "-c",
        "import sys;sys.stderr.write('boom: cannot open display\\n');sys.exit(3)",
    ]
    ws_cmd = [sys.executable, "-c", "import time;time.sleep(30)"]
    monkeypatch.setattr(novnc, "build_vnc_command", lambda *a, **k: (list(vnc_cmd), list(ws_cmd)))
    monkeypatch.setattr(novnc, "_named_websockify", lambda command: command)
    monkeypatch.setattr(novnc.subprocess, "Popen", recording_popen)

    with pytest.raises(RuntimeError, match="x11vnc exited immediately") as err:
        novnc.spawn(":99", "1280x800x24")

    assert "boom: cannot open display" in str(err.value)
    # websockify had already started; both it and x11vnc are gone.
    assert len(procs) == 2
    assert all(proc.poll() is not None for proc in procs)


def test_parse_novnc_line_edges():
    assert parse_novnc_line("NOVNC:6081:secret") == (6081, "secret")
    assert parse_novnc_line("other") is None
    assert parse_novnc_line("NOVNC:6081") is None
    assert parse_novnc_line("NOVNC:not-a-port:secret") is None
    assert parse_novnc_line("NOVNC:6081:") is None


def test_novnc_requires_virtual_headless(monkeypatch, capsys):
    monkeypatch.setattr(runner, "HEADLESS", True)
    monkeypatch.setattr(runner, "load_profile", lambda name: Profile(name=name, novnc=True))

    code = asyncio.run(runner.run_browser("p", "None", "windows"))

    assert code == 1
    assert "LAUNCH_FAILED: novnc requires HEADLESS=virtual" in capsys.readouterr().out


class FakeLauncher:
    def __init__(self, endpoints):
        self._endpoints = endpoints

    def novnc_endpoint(self, name):
        return self._endpoints.get(name)


def _client(monkeypatch, tmp_path, endpoints, api_token=""):
    from src.api.app import create_app
    from src.api.routes import stream as stream_mod
    from src.core.container import Container

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(stream_mod, "API_TOKEN", api_token)
    container = Container()
    container._instances["bl"] = FakeLauncher(endpoints)
    # The noVNC routes resolve the profile (404 / engine guard) before the
    # launcher's endpoint lookup.
    for name in endpoints:
        container.profile_manager.add_profile(name, "", "windows")
    return TestClient(create_app(container), base_url="http://127.0.0.1")


def test_page_injects_the_novnc_token(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path, {"alice": (6081, "secret-token")})

    response = client.get("/p/alice/vnc?token=api-token&autoconnect=1&resize=scale")

    assert response.status_code == 200
    body = response.text
    assert "noVNC" in body
    assert '<base href="/p/alice/vnc/">' in body
    assert "p/alice/vnc/websockify?token=secret-token" in body


def test_page_rejects_a_wrong_api_token(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path, {"alice": (6081, "secret")}, api_token="api-secret")

    response = client.get("/p/alice/vnc?token=wrong")

    assert response.status_code == 401


def test_websockify_proxy_rejects_a_wrong_token(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path, {"alice": (6081, "secret-token")})

    with (
        pytest.raises(WebSocketDenialResponse) as denied,
        client.websocket_connect("/p/alice/vnc/websockify?token=wrong"),
    ):
        pass

    assert denied.value.status_code == 401


_FAKE_PROC = (
    "import ctypes, sys, time\n"
    "ctypes.CDLL(None).prctl(15, sys.argv[1].encode(), 0, 0, 0)\n"
    "print('ready', flush=True)\n"
    "time.sleep(60)\n"
)

linux_only = pytest.mark.skipif(
    not pathlib.Path("/proc/self/stat").exists(), reason="records read /proc (Linux)"
)


def _spawn(name):
    proc = subprocess.Popen(
        [sys.executable, "-c", _FAKE_PROC, name], stdout=subprocess.PIPE, text=True
    )
    assert proc.stdout.readline().strip() == "ready"
    return proc


def _gone(proc, timeout=5.0):
    deadline = time.monotonic() + timeout
    while proc.poll() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    return proc.poll() is not None


@linux_only
def test_display_records_and_stops_extra_pids(monkeypatch, tmp_path):
    monkeypatch.setattr(display.tempfile, "gettempdir", lambda: str(tmp_path))
    run_dir = display._run_dir()
    assert run_dir is not None
    xvfb, vnc, ws, wm, plain = (
        _spawn(n) for n in ("Xvfb", "x11vnc", "websockify", "openbox", "plain")
    )
    try:
        display.record(xvfb.pid, ":99", extra_pids=[vnc.pid, ws.pid, wm.pid, plain.pid])
        rec = display._load(run_dir / f"{os.getpid()}.json")
        assert json.loads((run_dir / f"{os.getpid()}.json").read_text())["extra"]
        assert [pid for pid, _start in rec["extra"]] == [vnc.pid, ws.pid, wm.pid, plain.pid]

        assert display._stop(rec, grace=0.3) is True

        assert _gone(xvfb) and _gone(vnc) and _gone(ws) and _gone(wm)
        assert plain.poll() is None  # not on the process-name whitelist
    finally:
        for proc in (xvfb, vnc, ws, wm, plain):
            if proc.poll() is None:
                proc.kill()
            proc.wait()
        display.clear()


def test_websockify_proxy_enables_a_heartbeat(monkeypatch):
    # A client that disappears without FIN (NAT timeout, network drop) leaves
    # both pumps blocked; the heartbeat turns that into a closed upstream, so
    # the existing cleanup path runs instead of leaking the session.
    from src.api.routes import stream as stream_mod

    captured: dict = {}

    class FakeUpstream:
        async def close(self):
            pass

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def ws_connect(self, url, **kwargs):
            captured["url"] = url
            captured.update(kwargs)
            return FakeUpstream()

    class FakeWebSocket:
        def __init__(self):
            from types import SimpleNamespace

            launcher = SimpleNamespace(novnc_endpoint=lambda name: (6081, "secret-token"))
            pm = SimpleNamespace(profiles={"alice": SimpleNamespace(engine="camoufox")})
            activity = SimpleNamespace(
                viewer_join=lambda name: None, viewer_leave=lambda name: None
            )
            self.app = SimpleNamespace(
                state=SimpleNamespace(
                    container=SimpleNamespace(
                        browser_launcher=launcher, profile_manager=pm, activity=activity
                    )
                )
            )
            self.accepted = False

        async def accept(self):
            self.accepted = True

    async def noop_bridge(websocket, upstream):
        return

    monkeypatch.setattr(stream_mod.aiohttp, "ClientSession", FakeSession)
    monkeypatch.setattr(stream_mod, "_bridge", noop_bridge)

    websocket = FakeWebSocket()
    asyncio.run(stream_mod.vnc_websockify(websocket, "alice", token="secret-token"))

    assert websocket.accepted
    assert captured["url"] == "ws://127.0.0.1:6081/"
    assert captured["heartbeat"] == 30
