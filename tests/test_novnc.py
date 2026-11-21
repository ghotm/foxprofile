"""noVNC: dynamic ports, command lines, runner gate, reverse proxy and cleanup."""

import asyncio
import json
import os
import pathlib
import subprocess
import sys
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
