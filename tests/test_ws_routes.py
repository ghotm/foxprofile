import asyncio

import pytest
from fastapi.testclient import TestClient

from src.api.app import create_app
from src.api.schemas.browser import WsEndpointResponse
from src.core import config as config_mod
from src.core.container import Container
from src.models.profile import Profile
from src.services.browser import launcher as launcher_mod
from src.services.browser.launcher import BrowserLauncher, public_ws_url


def test_ws_endpoint_uses_public_host():
    url = public_ws_url("alice", "tok", host="nuc.lan")
    assert url == "ws://nuc.lan:9300/p/alice?token=tok"


def test_ws_response_shape():
    r = WsEndpointResponse(name="alice", url="ws://x/p/alice?token=t", locked=False)
    assert r.model_dump() == {"name": "alice", "url": "ws://x/p/alice?token=t", "locked": False}


def test_public_ws_url_quotes_the_token(monkeypatch):
    monkeypatch.setattr(config_mod, "WS_PORT", 9300)
    assert public_ws_url("alice", "a b&c", host="host") == (
        "ws://host:9300/p/alice?token=a%20b%26c"
    )


def test_public_ws_url_drops_a_request_port():
    assert public_ws_url("alice", "t", host="nuc.lan:8000") == "ws://nuc.lan:9300/p/alice?token=t"


def test_public_ws_url_keeps_an_ipv6_literal():
    assert public_ws_url("alice", "t", host="[::1]:8000") == ("ws://[::1]:9300/p/alice?token=t")


class FakeGatekeeper:
    """Records what the launcher registers; no socket is opened."""

    def __init__(self) -> None:
        self.upstreams: dict[str, str] = {}
        self.locked: set[str] = set()

    def register(self, name, ws_url):
        self.upstreams[name] = ws_url

    def unregister(self, name):
        self.upstreams.pop(name, None)

    def has_upstream(self, name):
        return name in self.upstreams

    def is_locked(self, name):
        return name in self.locked


class _Stdout:
    def __init__(self, lines):
        self._lines = list(lines)

    def readline(self):
        return self._lines.pop(0) if self._lines else ""

    def close(self):
        pass


class _FakeProc:
    def __init__(self, lines=()):
        self.stdout = _Stdout(lines)
        self.returncode = None

    def poll(self):
        return None


def _monitor(bl, lines, name="alice"):
    result = launcher_mod._LaunchResult()
    ready = []
    bl._monitor_process(
        _FakeProc(lines), name, lambda m: None, lambda: ready.append(1), lambda: None, result
    )
    return result, ready


def _launcher(gatekeeper=None):
    bl = BrowserLauncher(gatekeeper=gatekeeper or FakeGatekeeper())
    return bl


def test_monitor_registers_the_full_ws_url():
    bl = _launcher()
    result, ready = _monitor(
        bl,
        ["WS:9300\n", "WSURL:ws://[::1]:9300/abc\n", "BROWSER_STARTED\n"],
    )
    assert bl._gatekeeper.upstreams == {"alice": "ws://[::1]:9300/abc"}
    assert result.ok is True
    assert len(ready) == 1


def test_monitor_does_not_register_a_bare_port_before_the_endpoint():
    bl = _launcher()
    _monitor(bl, ["WS:9300\n"])
    assert bl._gatekeeper.upstreams == {}


def test_monitor_falls_back_to_the_port_when_no_url_arrives():
    bl = _launcher()
    _monitor(bl, ["WS:9311\n", "BROWSER_STARTED\n"])
    assert bl._gatekeeper.upstreams == {"alice": "ws://127.0.0.1:9311/"}


def test_stop_profile_unregisters_the_upstream(monkeypatch):
    fake = FakeGatekeeper()
    bl = _launcher(fake)
    fake.register("alice", "ws://[::1]:9300/abc")
    bl._active_sessions["alice"] = _FakeProc()
    terminations = []
    monkeypatch.setattr(launcher_mod, "terminate", lambda *a, **k: terminations.append(a))

    assert bl.stop_profile("alice") is True

    assert fake.upstreams == {}
    assert terminations


def test_explicit_lock_merges_with_the_external_lock():
    fake = FakeGatekeeper()
    bl = _launcher(fake)

    fake.locked.add("alice")
    assert bl.is_locked("alice") is True

    assert bl.lock("bob") is True
    assert bl.is_locked("bob") is True
    assert bl.unlock("bob") is False
    assert bl.is_locked("bob") is False


def test_ws_url_is_none_when_the_profile_is_not_exposed():
    bl = _launcher()
    assert bl.ws_url("alice", host="nuc.lan") is None

    bl._gatekeeper.register("alice", "ws://[::1]:9300/abc")
    assert bl.ws_url("alice", host="nuc.lan") == "ws://nuc.lan:9300/p/alice?token="


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config_mod, "PUBLIC_WS_HOST", "")
    container = Container()
    bl = container.browser_launcher
    fake = FakeGatekeeper()
    monkeypatch.setattr(bl, "_gatekeeper", fake)
    client = TestClient(create_app(container), base_url="http://127.0.0.1")
    response = client.post("/api/v1/profiles", json={"name": "alice"})
    assert response.status_code in (200, 201)
    return client, bl, fake


def test_ws_endpoint_is_404_when_the_browser_is_not_running(api):
    client, bl, fake = api
    assert client.get("/api/v1/browser/alice/ws").status_code == 404


def test_ws_endpoint_returns_the_entry_url(api, monkeypatch):
    client, bl, fake = api
    monkeypatch.setattr(bl, "is_running", lambda name: True)
    fake.register("alice", "ws://[::1]:9300/abc")

    response = client.get("/api/v1/browser/alice/ws")

    assert response.status_code == 200
    assert response.json() == {
        "name": "alice",
        "url": "ws://127.0.0.1:9300/p/alice?token=",
        "locked": False,
    }


def test_ws_endpoint_prefers_the_public_host_config(api, monkeypatch):
    client, bl, fake = api
    monkeypatch.setattr(bl, "is_running", lambda name: True)
    monkeypatch.setattr(config_mod, "PUBLIC_WS_HOST", "edge.example")
    fake.register("alice", "ws://[::1]:9300/abc")

    # Host 必须是 loopback：无 token 时 LocalOnlyGuard 拒绝别的 Host 头。
    response = client.get("/api/v1/browser/alice/ws", headers={"Host": "localhost:8000"})

    assert response.json()["url"] == "ws://edge.example:9300/p/alice?token="


def test_ws_endpoint_drops_the_port_of_the_request_host(api, monkeypatch):
    client, bl, fake = api
    monkeypatch.setattr(bl, "is_running", lambda name: True)
    fake.register("alice", "ws://[::1]:9300/abc")

    response = client.get("/api/v1/browser/alice/ws", headers={"Host": "localhost:8000"})

    assert response.json()["url"] == "ws://localhost:9300/p/alice?token="


def test_ws_lock_round_trip(api):
    client, bl, fake = api

    locked = client.post("/api/v1/browser/alice/ws-lock")
    assert locked.status_code == 200
    assert locked.json() == {"name": "alice", "locked": True}

    unlocked = client.delete("/api/v1/browser/alice/ws-lock")
    assert unlocked.status_code == 200
    assert unlocked.json() == {"name": "alice", "locked": False}


def test_deleting_a_locked_profile_clears_its_stale_lock(api, monkeypatch):
    client, bl, fake = api
    client.post("/api/v1/browser/alice/ws-lock")
    assert bl.is_locked("alice") is True

    assert client.delete("/api/v1/profiles/alice").status_code == 200
    assert bl.is_locked("alice") is False

    # Re-creating the same name must not inherit the old lock.
    assert client.post("/api/v1/profiles", json={"name": "alice"}).status_code == 201
    monkeypatch.setattr(bl, "start_thread", lambda *a, **k: True)
    monkeypatch.setattr(bl, "wait_for_launch", lambda *a, **k: (True, None))
    launched = client.post("/api/v1/browser/alice/launch")

    assert launched.status_code == 200
    assert launched.json()["success"] is True


def test_renaming_a_locked_profile_drops_the_lock_on_the_old_name(api):
    client, bl, fake = api
    client.post("/api/v1/browser/alice/ws-lock")
    assert bl.is_locked("alice") is True

    renamed = client.patch("/api/v1/profiles/alice", json={"name": "bob"})

    assert renamed.status_code == 200
    assert renamed.json()["name"] == "bob"
    assert bl.is_locked("alice") is False
    assert bl.is_locked("bob") is False


def test_page_actions_answer_409_while_locked(api):
    client, bl, fake = api
    client.post("/api/v1/browser/alice/ws-lock")

    response = client.get("/api/v1/browser/alice/page/tabs")

    assert response.status_code == 409
    assert response.json()["detail"] == "profile_busy"


def test_launch_answers_409_while_locked(api):
    client, bl, fake = api
    client.post("/api/v1/browser/alice/ws-lock")

    response = client.post("/api/v1/browser/alice/launch")

    assert response.status_code == 409
    assert response.json()["detail"] == "profile_busy"


def test_ws_state_exports_the_storage_state(api, monkeypatch):
    client, bl, fake = api
    calls = []

    def control(name, action, params=None, timeout=60):
        calls.append((name, action, params))
        return {"cookies": [], "origins": []}

    monkeypatch.setattr(bl, "control", control)

    response = client.get("/api/v1/browser/alice/ws-state")

    assert response.status_code == 200
    assert response.json() == {"cookies": [], "origins": []}
    assert calls == [("alice", "export_state", {})]


def test_control_exports_the_storage_state():
    from src.services.browser.control import PageController

    class Context:
        pages = []

        async def storage_state(self):
            return {"cookies": [{"name": "sid"}], "origins": []}

    result = asyncio.run(PageController(Context()).dispatch("export_state", {}))
    assert result == {"cookies": [{"name": "sid"}], "origins": []}


class _LifespanGatekeeper:
    def __init__(self):
        self.started = []
        self.stopped = 0

    async def start(self, host, port):
        self.started.append((host, port))

    async def stop(self):
        self.stopped += 1


def test_lifespan_starts_and_stops_the_gatekeeper(tmp_path, monkeypatch):
    import src.api.app as app_mod

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(app_mod, "WS_MODE", True)
    container = Container()
    fake = _LifespanGatekeeper()
    container._instances["gk"] = fake

    with TestClient(create_app(container)):
        pass

    assert fake.started == [(app_mod.API_HOST, app_mod.WS_PORT)]
    assert fake.stopped == 1


def test_lifespan_leaves_the_gatekeeper_closed_outside_ws_mode(tmp_path, monkeypatch):
    import src.api.app as app_mod

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(app_mod, "WS_MODE", False)
    container = Container()
    fake = _LifespanGatekeeper()
    container._instances["gk"] = fake

    with TestClient(create_app(container)):
        pass

    assert fake.started == []
    assert fake.stopped == 0


def test_profile_is_still_required_for_the_ws_endpoints(api):
    client, bl, fake = api
    assert client.get("/api/v1/browser/ghost/ws").status_code == 404
    assert client.post("/api/v1/browser/ghost/ws-lock").status_code == 404
    assert client.delete("/api/v1/browser/ghost/ws-lock").status_code == 404


def test_launcher_registers_and_unregisters_through_the_monitor(monkeypatch):
    # End to end over the launcher's own state: start, announce, stop.
    monkeypatch.setattr(launcher_mod, "spawn_browser", lambda profile: _FakeProc())
    monkeypatch.setattr(launcher_mod, "wait_for_exit", lambda *a: None)
    monkeypatch.setattr(launcher_mod, "terminate", lambda *a, **k: None)
    fake = FakeGatekeeper()
    bl = _launcher(fake)
    bl._monitor_process = lambda proc, name, *args: fake.register(name, "ws://[::1]:9300/abc")

    assert bl.start_thread(Profile(name="alice"), lambda m: None)
    assert fake.upstreams == {"alice": "ws://[::1]:9300/abc"}
    assert bl.stop_profile("alice")
    assert fake.upstreams == {}
