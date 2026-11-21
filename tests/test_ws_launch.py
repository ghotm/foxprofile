import asyncio
import json
import os
import pathlib
import signal
import sys
import textwrap
import time

import pytest

from src.services.browser import ws_launch
from src.services.browser.ws_launch import (
    build_server_options,
    camelize_options,
    node_executable,
    parse_ws_line,
    spawn_server,
)


def test_camelize_keeps_leading_underscore():
    out = camelize_options({"firefox_user_prefs": {"a": 1}, "_sharedBrowser": True})
    assert out == {"firefoxUserPrefs": {"a": 1}, "_sharedBrowser": True}


def test_build_server_options_adds_persistent_shared(tmp_path):
    opts = build_server_options(
        base={"executable_path": "/x/firefox", "headless": False},
        profile_dir=tmp_path,
        display=":99",
    )
    assert opts["_userDataDir"] == str(tmp_path)
    assert opts["_sharedBrowser"] is True
    assert opts["env"]["DISPLAY"] == ":99"
    assert "humanize" not in opts


def test_parse_ws_line():
    assert parse_ws_line("Websocket endpoint: ws://127.0.0.1:45123/abc") == (
        "ws://127.0.0.1:45123/abc"
    )
    assert parse_ws_line("noise") is None


def test_node_executable_points_into_playwright_driver():
    node = node_executable()
    assert os.sep in node
    assert os.path.basename(node) in ("node", "node.exe")


# Stands in for launch_server.js: reads the base64 options from stdin, checks
# the private options, reports the endpoint, then waits for stdin to close.
FAKE_SERVER = """
import base64, json, sys

opts = json.loads(base64.b64decode(sys.stdin.readline()))
if opts.get("_sharedBrowser") is not True:
    print("LAUNCH_FAILED: _sharedBrowser missing")
    sys.exit(1)
port = int(opts["env"]["DISPLAY"][1:])
print("WS:" + str(port))
print("Websocket endpoint: ws://127.0.0.1:%d/abc" % port)
sys.stdout.flush()
sys.stdin.read()  # keep running until the parent closes stdin
print("STOPPED")
"""


def fake_server(tmp_path):
    script = tmp_path / "fake_server.py"
    script.write_text(textwrap.dedent(FAKE_SERVER), encoding="utf-8")
    return script


def test_spawn_server_round_trip(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ws_launch, "_driver_paths", lambda: (sys.executable, str(tmp_path)))
    monkeypatch.setattr(ws_launch, "_SCRIPT", str(fake_server(tmp_path)))
    opts = build_server_options(
        base={"executable_path": "/x/firefox", "headless": False},
        profile_dir=tmp_path,
        display=":55",
    )
    lines: list[str] = []

    async def scenario():
        server = await spawn_server("p1", opts, lines.append)
        assert server.ws_url == "ws://127.0.0.1:55/abc"
        assert server.port == 55
        assert lines == []
        # The launch server owns a process group of its own, so a stop can
        # signal the browser it forked along with node.
        if hasattr(os, "getpgid"):
            assert server.proc.pid is not None
            assert os.getpgid(server.proc.pid) != os.getpgid(0)
        await server.stop()
        assert server.proc.returncode == 0

    asyncio.run(scenario())
    # The runner protocol line is reported on our stdout, not through `log`.
    assert "WS:55" in capsys.readouterr().out


def test_spawn_server_reports_launch_failure(tmp_path, monkeypatch):
    script = tmp_path / "fake_server.py"
    script.write_text("import sys\nprint('LAUNCH_FAILED: nope')\nsys.exit(1)\n", encoding="utf-8")
    monkeypatch.setattr(ws_launch, "_driver_paths", lambda: (sys.executable, str(tmp_path)))
    monkeypatch.setattr(ws_launch, "_SCRIPT", str(script))
    opts = build_server_options(base={}, profile_dir=tmp_path, display=":0")

    async def scenario():
        with pytest.raises(RuntimeError, match="nope"):
            await spawn_server("p1", opts, lambda _line: None)

    asyncio.run(scenario())


NOISY_SERVER = """
import base64, json, sys

opts = json.loads(base64.b64decode(sys.stdin.readline()))
port = int(opts["env"]["DISPLAY"][1:])
print("WS:" + str(port))
print("Websocket endpoint: ws://127.0.0.1:%d/abc" % port)
sys.stdout.flush()
for i in range(20000):
    print("noise %d %s" % (i, "x" * 200))
print("LAST-LINE")
sys.stdout.flush()
sys.stdin.read()  # keep running until the parent closes stdin
print("STOPPED")
"""

SPAM_SERVER = """
import sys, time

while True:
    print("spam")
    sys.stdout.flush()
    time.sleep(0.05)
"""


def test_spawn_server_drains_output_after_handshake(tmp_path, monkeypatch):
    # Without the background drain the ~4 MB burst fills the pipe buffer: the
    # fake server blocks on write and never reads stdin, so stop() can only
    # terminate it. With a drain it exits cleanly (return code 0).
    script = tmp_path / "noisy_server.py"
    script.write_text(textwrap.dedent(NOISY_SERVER), encoding="utf-8")
    monkeypatch.setattr(ws_launch, "_driver_paths", lambda: (sys.executable, str(tmp_path)))
    monkeypatch.setattr(ws_launch, "_SCRIPT", str(script))
    opts = build_server_options(base={}, profile_dir=tmp_path, display=":66")

    async def scenario():
        server = await spawn_server("p1", opts, lambda _line: None)
        assert server.port == 66
        await server.stop()
        assert server.proc.returncode == 0
        # The tail keeps the last lines, so a failed stop stays diagnosable.
        assert "LAST-LINE" in server.tail

    asyncio.run(scenario())


def test_spawn_server_uses_one_overall_deadline(tmp_path, monkeypatch):
    # Every spam line used to reset a per-read timer, so a chatty log stream
    # (GLib/GTK warnings during Firefox startup) could postpone the timeout
    # forever. The deadline must be measured once, across all reads.
    script = tmp_path / "spam_server.py"
    script.write_text(textwrap.dedent(SPAM_SERVER), encoding="utf-8")
    monkeypatch.setattr(ws_launch, "_driver_paths", lambda: (sys.executable, str(tmp_path)))
    monkeypatch.setattr(ws_launch, "_SCRIPT", str(script))
    opts = build_server_options(base={}, profile_dir=tmp_path, display=":1")

    async def scenario():
        loop = asyncio.get_running_loop()
        started = loop.time()
        with pytest.raises(ws_launch.WsLaunchError, match="within 0.3s"):
            # The outer bound keeps a regression from hanging the suite.
            await asyncio.wait_for(
                spawn_server("p1", opts, lambda _line: None, timeout=0.3),
                timeout=5,
            )
        assert loop.time() - started < 5

    asyncio.run(scenario())


def test_launch_server_js_reports_launch_failure(tmp_path):
    # End-to-end through the real node driver and launch_server.js: a missing
    # executable fails fast, so this needs no browser and no network.
    opts = build_server_options(
        base={"executable_path": str(tmp_path / "missing-firefox"), "headless": True},
        profile_dir=tmp_path,
        display=":99",
    )

    async def scenario():
        with pytest.raises(RuntimeError, match="LAUNCH_FAILED"):
            await spawn_server("p1", opts, lambda _line: None, timeout=60)

    asyncio.run(scenario())


def test_launch_server_js_round_trip_with_fake_driver(tmp_path, monkeypatch):
    # Real launch_server.js and real node, with a stub playwright driver: proves
    # the base64/stdin handshake and the WS/endpoint protocol without a browser.
    driver = tmp_path / "driver"
    driver.mkdir()
    (driver / "index.js").write_text(
        textwrap.dedent(
            """
            module.exports = {
              firefox: {
                launchServer: async (options) => {
                  console.log('OPTIONS:' + JSON.stringify(options));
                  return {
                    wsEndpoint: () => 'ws://127.0.0.1:4567/xyz',
                    close: () => Promise.resolve(),
                  };
                },
              },
            };
            """
        ),
        encoding="utf-8",
    )
    node = node_executable()
    monkeypatch.setattr(ws_launch, "_driver_paths", lambda: (node, str(driver)))
    opts = build_server_options(
        base={"executable_path": "/x/firefox", "headless": False},
        profile_dir=tmp_path,
        display=":77",
    )
    lines: list[str] = []

    async def scenario():
        server = await spawn_server("p1", opts, lines.append, timeout=30)
        assert server.ws_url == "ws://127.0.0.1:4567/xyz"
        assert server.port == 4567
        await server.stop()
        assert server.proc.returncode == 0

    asyncio.run(scenario())
    options_line = next(line for line in lines if "OPTIONS:" in line)
    received = json.loads(options_line.split("OPTIONS:", 1)[1])
    assert received["_sharedBrowser"] is True
    assert received["_userDataDir"] == str(tmp_path)
    assert received["env"]["DISPLAY"] == ":77"
    assert "humanize" not in received


def test_ws_server_stop_terminates_after_timeout(monkeypatch):
    monkeypatch.setattr(ws_launch, "_STOP_TIMEOUT", 0.05)

    class FakeStdin:
        closed = False

        def close(self):
            self.closed = True

    class FakeProc:
        pid = None
        returncode = None

        def __init__(self):
            self.stdin = FakeStdin()
            self.terminated = False
            self.killed = False

        async def wait(self):
            await asyncio.sleep(10)
            return 0

        def terminate(self):
            self.terminated = True
            self.returncode = 0

        def kill(self):
            self.killed = True
            self.returncode = -9

    proc = FakeProc()
    asyncio.run(ws_launch.WsServer(proc, "ws://127.0.0.1:1/abc", 1).stop())
    assert proc.stdin.closed is True
    assert proc.terminated is True


# Ignores SIGTERM and never exits on stdin EOF: only SIGKILL can end it.
STUBBORN_SERVER = """
import base64, json, signal, sys, time

signal.signal(signal.SIGTERM, lambda *_: None)
opts = json.loads(base64.b64decode(sys.stdin.readline()))
port = int(opts["env"]["DISPLAY"][1:])
print("WS:" + str(port))
print("Websocket endpoint: ws://127.0.0.1:%d/abc" % port)
sys.stdout.flush()
while True:
    time.sleep(0.05)
"""

# Same, plus a child that also ignores SIGTERM: only a process-group signal
# can take the whole tree down.
STUBBORN_TREE_SERVER = """
import base64, json, os, signal, subprocess, sys, time

signal.signal(signal.SIGTERM, lambda *_: None)
opts = json.loads(base64.b64decode(sys.stdin.readline()))
port = int(opts["env"]["DISPLAY"][1:])
child = subprocess.Popen(
    [sys.executable, "-c", "import signal,time; signal.signal(signal.SIGTERM, lambda *_: None); time.sleep(120)"]
)
print("CHILD:" + str(child.pid))
print("WS:" + str(port))
print("Websocket endpoint: ws://127.0.0.1:%d/abc" % port)
sys.stdout.flush()
os.close(1)
while True:
    time.sleep(0.05)
"""


def _stubborn_script(tmp_path, body: str) -> str:
    script = tmp_path / "stubborn_server.py"
    script.write_text(textwrap.dedent(body), encoding="utf-8")
    return str(script)


def _process_alive(pid: int) -> bool:
    """True while ``pid`` runs; a zombie counts as dead (it only needs reaping)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        state = pathlib.Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1][0]
    except (OSError, IndexError):
        return True
    return state != "Z"


@pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="needs POSIX signals")
def test_ws_server_stop_kills_a_server_that_ignores_sigterm(tmp_path, monkeypatch):
    # A hung browser close used to leave node (and Firefox) alive after the
    # runner exited: the profile lock then made the next launch fail. stop()
    # must escalate past SIGTERM to SIGKILL and still return promptly.
    monkeypatch.setattr(ws_launch, "_STOP_TIMEOUT", 0.2)
    monkeypatch.setattr(ws_launch, "_driver_paths", lambda: (sys.executable, str(tmp_path)))
    monkeypatch.setattr(ws_launch, "_SCRIPT", str(_stubborn_script(tmp_path, STUBBORN_SERVER)))
    opts = build_server_options(base={}, profile_dir=tmp_path, display=":88")

    async def scenario():
        server = await spawn_server("p1", opts, lambda _line: None)
        started = asyncio.get_running_loop().time()
        await asyncio.wait_for(server.stop(), timeout=10)
        elapsed = asyncio.get_running_loop().time() - started
        assert server.proc.returncode == -signal.SIGKILL
        assert elapsed < 5

    asyncio.run(scenario())


@pytest.mark.skipif(
    not pathlib.Path("/proc").is_dir(), reason="needs /proc to tell zombies from live processes"
)
def test_ws_server_stop_kills_the_whole_process_group(tmp_path, monkeypatch):
    monkeypatch.setattr(ws_launch, "_STOP_TIMEOUT", 0.2)
    monkeypatch.setattr(ws_launch, "_driver_paths", lambda: (sys.executable, str(tmp_path)))
    monkeypatch.setattr(ws_launch, "_SCRIPT", str(_stubborn_script(tmp_path, STUBBORN_TREE_SERVER)))
    opts = build_server_options(base={}, profile_dir=tmp_path, display=":89")
    lines: list[str] = []

    async def scenario():
        server = await spawn_server("p1", opts, lines.append)
        child_pid = int(next(line for line in lines if "CHILD:" in line).split(":")[1])
        assert _process_alive(child_pid)
        await asyncio.wait_for(server.stop(), timeout=10)
        deadline = time.monotonic() + 3
        while _process_alive(child_pid) and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        assert not _process_alive(child_pid)

    asyncio.run(scenario())
