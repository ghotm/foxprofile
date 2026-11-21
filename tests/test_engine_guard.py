"""WS direct access, noVNC and captcha solving are Camoufox-only features.

A Chrome profile must answer ``engine_not_supported`` (400) instead of the
misleading 404 the routes used to return. Ordinary page actions keep working.
"""

import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketDenialResponse

from src.api.app import create_app
from src.core.container import Container
from src.services.browser import chrome_prefetch


@pytest.fixture
def client(tmp_path, monkeypatch):
    # profiles.json and data dirs are relative to the working directory.
    from src.api.routes import stream as stream_mod

    monkeypatch.chdir(tmp_path)
    # Creating a Chrome profile must not start a real ~150 MB download.
    monkeypatch.setattr(chrome_prefetch, "start", lambda log=None: False)
    # The noVNC page accepts any token when the API has none configured.
    monkeypatch.setattr(stream_mod, "API_TOKEN", "")
    return TestClient(create_app(Container()), base_url="http://127.0.0.1")


@pytest.fixture
def chrome(client):
    response = client.post("/api/v1/profiles", json={"name": "chrome1", "engine": "chrome"})
    assert response.status_code == 201
    return client


@pytest.fixture
def camoufox(client):
    response = client.post("/api/v1/profiles", json={"name": "fox1"})
    assert response.status_code == 201
    return client


CHROME_CALLS = [
    ("GET", "/api/v1/browser/chrome1/ws", None),
    ("POST", "/api/v1/browser/chrome1/ws-lock", None),
    ("DELETE", "/api/v1/browser/chrome1/ws-lock", None),
    ("GET", "/api/v1/browser/chrome1/ws-state", None),
    ("POST", "/api/v1/browser/chrome1/page/detect-captcha", None),
    ("POST", "/api/v1/browser/chrome1/page/solve-captcha", {"kind": "turnstile"}),
    ("GET", "/p/chrome1/vnc", None),
]


@pytest.mark.parametrize(("method", "path", "body"), CHROME_CALLS)
def test_chrome_profile_gets_engine_not_supported(chrome, method, path, body):
    response = chrome.request(method, path, json=body)

    assert response.status_code == 400
    assert response.json()["detail"].startswith("engine_not_supported")


def test_chrome_profile_websockify_is_denied_before_the_handshake(chrome):
    with (
        pytest.raises(WebSocketDenialResponse) as denied,
        chrome.websocket_connect("/p/chrome1/vnc/websockify?token=x"),
    ):
        pass

    assert denied.value.status_code == 400
    assert b"engine_not_supported" in denied.value.content


def test_camoufox_profile_passes_the_engine_guard(camoufox, monkeypatch):
    bl = camoufox.app.state.container.browser_launcher

    def control(name, action, params=None, timeout=60):
        if action == "detect_captcha":
            return {"type": None}
        if action == "solve_captcha":
            return {"solved": True, "type": params["kind"]}
        return {"cookies": [], "origins": []}

    monkeypatch.setattr(bl, "control", control)

    assert camoufox.get("/api/v1/browser/fox1/ws").json()["detail"] == "Browser is not running"
    assert camoufox.get("/api/v1/browser/fox1/ws-state").status_code == 200
    assert camoufox.post("/api/v1/browser/fox1/page/detect-captcha").json() == {"type": None}
    assert camoufox.post(
        "/api/v1/browser/fox1/page/solve-captcha", json={"kind": "turnstile"}
    ).json() == {"solved": True, "type": "turnstile"}

    locked = camoufox.post("/api/v1/browser/fox1/ws-lock")
    assert locked.status_code == 200
    assert camoufox.delete("/api/v1/browser/fox1/ws-lock").status_code == 200

    novnc = camoufox.get("/p/fox1/vnc")
    assert novnc.status_code == 404
    assert novnc.json()["detail"] == "noVNC is not available for 'fox1'"


def test_navigate_is_not_restricted_for_chrome(chrome, monkeypatch):
    bl = chrome.app.state.container.browser_launcher
    monkeypatch.setattr(bl, "control", lambda *args, **kwargs: {"url": "about:blank"})

    response = chrome.post("/api/v1/browser/chrome1/page/navigate", json={"url": "about:blank"})

    assert response.status_code == 200
    assert "engine_not_supported" not in response.text
