"""``/browser/{name}/page/{action}`` 统一入口的端到端透传测试。

每个动作都必须把正确的 action 名与参数交给 launcher.control，并且每次都
调用 activity tracker 的 ``touch``（REST/MCP 页面操作也是活跃信号）。
"""

from __future__ import annotations

import base64

import pytest
from fastapi.testclient import TestClient

from src.api import auth
from src.api.app import create_app
from src.api.dependencies import get_browser_launcher, get_profile_manager
from src.core.container import Container
from src.models.profile import Profile

TOKEN = "t" * 32
BASE = "/api/v1/browser/p/page"
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n").decode()


class FakeLauncher:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.locked = False

    def is_locked(self, name: str) -> bool:
        return self.locked

    def control(self, name: str, action: str, params: dict, timeout: float = 60):
        self.calls.append((name, action, params, timeout))
        if action == "screenshot":
            # 模拟 control.screenshot 的新返回：image_base64/image_format 恒定，
            # png_base64 只在 png 时保留（MCP browser_screenshot 的兼容键）。
            image_format = params.get("image_format", "png")
            result = {
                "image_base64": PNG,
                "image_format": image_format,
                "url": "https://example.com",
                "title": "T",
            }
            if image_format == "png":
                result["png_base64"] = PNG
            return result
        return {"action": action, "params": params}


class FakeProfileManager:
    profiles = {"p": Profile(name="p")}


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(auth, "API_TOKEN", TOKEN)
    container = Container()
    launcher = FakeLauncher()
    touches: list[str] = []
    real_touch = container.activity.touch

    def touch(name: str) -> None:
        touches.append(name)
        real_touch(name)

    monkeypatch.setattr(container.activity, "touch", touch)
    app = create_app(container)
    app.dependency_overrides[get_browser_launcher] = lambda: launcher
    app.dependency_overrides[get_profile_manager] = FakeProfileManager
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client, launcher, touches


@pytest.mark.parametrize(
    ("method", "path", "kwargs", "action", "params"),
    [
        (
            "post",
            "/click",
            {"json": {"selector": "#go"}},
            "click",
            {"selector": "#go", "timeout": 10_000},
        ),
        (
            "post",
            "/type",
            {"json": {"selector": "#q", "text": "hello"}},
            "type",
            {"selector": "#q", "text": "hello", "submit": False, "clear": True, "timeout": 10_000},
        ),
        (
            "post",
            "/evaluate",
            {"json": {"script": "document.title"}},
            "evaluate",
            {"script": "document.title"},
        ),
        (
            "post",
            "/scroll",
            {"json": {"dy": 300}},
            "scroll",
            {"dx": 0, "dy": 300},
        ),
        (
            "post",
            "/scroll",
            {"json": {"dx": 10, "dy": -20, "x": 5, "y": 6}},
            "scroll",
            {"dx": 10, "dy": -20, "x": 5, "y": 6},
        ),
        (
            "get",
            "/snapshot",
            {"params": {"max_chars": 1234}},
            "snapshot",
            {"max_chars": 1234},
        ),
        (
            "get",
            "/text",
            {"params": {"selector": "#q", "max_chars": 777}},
            "text",
            {"selector": "#q", "max_chars": 777},
        ),
        (
            "get",
            "/screenshot",
            {"params": {"format": "json"}},
            "screenshot",
            {"full_page": False, "image_format": "png", "quality": 75},
        ),
        ("get", "/tabs", {}, "tabs", {}),
    ],
)
def test_action_and_params_reach_control(api, method, path, kwargs, action, params) -> None:
    client, launcher, touches = api

    response = getattr(client, method)(BASE + path, headers=HEADERS, **kwargs)

    assert response.status_code == 200
    assert launcher.calls == [("p", action, params, 60)]
    assert touches == ["p"]


@pytest.mark.parametrize(("query", "expected"), [("true", True), ("false", False)])
def test_screenshot_forwards_full_page_as_a_bool(api, query, expected) -> None:
    client, launcher, touches = api

    response = client.get(
        f"{BASE}/screenshot",
        params={"full_page": query, "format": "json"},
        headers=HEADERS,
    )

    assert response.status_code == 200
    assert launcher.calls == [
        (
            "p",
            "screenshot",
            {"full_page": expected, "image_format": "png", "quality": 75},
            60,
        )
    ]
    assert touches == ["p"]


def test_screenshot_jpeg_forwards_format_and_quality(api) -> None:
    client, launcher, touches = api

    response = client.get(
        f"{BASE}/screenshot",
        params={"format": "jpeg", "quality": 60},
        headers=HEADERS,
    )

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/jpeg"
    assert launcher.calls == [
        ("p", "screenshot", {"full_page": False, "image_format": "jpeg", "quality": 60}, 60)
    ]
    assert touches == ["p"]


def test_screenshot_unknown_format_is_rejected(api) -> None:
    client, launcher, touches = api

    response = client.get(f"{BASE}/screenshot", params={"format": "webp"}, headers=HEADERS)

    assert response.status_code == 422
    assert launcher.calls == []
    assert touches == []


def test_screenshot_json_still_uses_png(api) -> None:
    client, launcher, touches = api

    response = client.get(f"{BASE}/screenshot", params={"format": "json"}, headers=HEADERS)

    assert response.status_code == 200
    assert launcher.calls == [
        ("p", "screenshot", {"full_page": False, "image_format": "png", "quality": 75}, 60)
    ]
    body = response.json()
    assert body["image_format"] == "png"
    assert body["image_base64"] == PNG
    # MCP 兼容键：browser_screenshot 仍读 png_base64。
    assert body["png_base64"] == PNG


def test_scroll_rejects_out_of_range_deltas(api) -> None:
    client, launcher, touches = api

    response = client.post(f"{BASE}/scroll", json={"dx": 30000}, headers=HEADERS)

    assert response.status_code == 422
    assert launcher.calls == []
    assert touches == []


def test_unknown_action_is_a_404(api) -> None:
    client, launcher, touches = api

    response = client.post(f"{BASE}/no-such-action", json={}, headers=HEADERS)

    assert response.status_code == 404
    assert launcher.calls == []
    assert touches == []
