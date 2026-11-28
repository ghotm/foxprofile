"""``GET /browser/{name}/page/screenshot`` 的 ETag / 304 行为。

面板轮询截图时会带上一次响应的 ``If-None-Match``：画面没变（字节相同）就
返回 304 空响应，省掉整帧传输；变了才返回 200 与新 ETag。304 省的是带宽，
服务端的截图成本仍然存在（control 每次都会被调用）。
"""

from __future__ import annotations

import base64
import hashlib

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
PNG_BYTES = b"\x89PNG\r\n\x1a\nfake-png-frame"
JPEG_BYTES = b"\xff\xd8fake-jpeg-frame"


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


class FakeLauncher:
    """control 按请求的 image_format 返回固定字节，便于核对 ETag。"""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def is_locked(self, name: str) -> bool:
        return False

    def control(self, name: str, action: str, params: dict, timeout: float = 60):
        self.calls.append((name, action, params, timeout))
        if action != "screenshot":
            return {}
        image_format = params.get("image_format", "png")
        raw = PNG_BYTES if image_format == "png" else JPEG_BYTES
        result = {
            "url": "https://example.com",
            "title": "T",
            "image_base64": _b64(raw),
            "image_format": image_format,
        }
        if image_format == "png":
            result["png_base64"] = result["image_base64"]
        return result


class FakeProfileManager:
    profiles = {"p": Profile(name="p")}


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(auth, "API_TOKEN", TOKEN)
    launcher = FakeLauncher()
    app = create_app(Container())
    app.dependency_overrides[get_browser_launcher] = lambda: launcher
    app.dependency_overrides[get_profile_manager] = FakeProfileManager
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client, launcher


def _etag(data: bytes) -> str:
    return f'"{hashlib.blake2b(data, digest_size=8).hexdigest()}"'


def test_first_request_returns_200_with_etag(api) -> None:
    client, launcher = api

    response = client.get(f"{BASE}/screenshot", params={"format": "jpeg"}, headers=HEADERS)

    assert response.status_code == 200
    assert response.content == JPEG_BYTES
    assert response.headers["etag"] == _etag(JPEG_BYTES)
    assert launcher.calls[-1][2] == {"full_page": False, "image_format": "jpeg", "quality": 75}


def test_same_if_none_match_returns_304_without_body(api) -> None:
    client, launcher = api
    etag = _etag(JPEG_BYTES)

    first = client.get(f"{BASE}/screenshot", params={"format": "jpeg"}, headers=HEADERS)
    assert first.status_code == 200

    second = client.get(
        f"{BASE}/screenshot",
        params={"format": "jpeg"},
        headers={**HEADERS, "If-None-Match": etag},
    )

    assert second.status_code == 304
    assert second.content == b""
    assert second.headers["etag"] == etag
    # 304 只省带宽：服务端仍然截了图（control 被再次调用）。
    assert len(launcher.calls) == 2


def test_different_etag_returns_the_frame_again(api) -> None:
    client, launcher = api

    first = client.get(f"{BASE}/screenshot", params={"format": "jpeg"}, headers=HEADERS)
    assert first.status_code == 200

    changed = client.get(
        f"{BASE}/screenshot",
        params={"format": "jpeg"},
        headers={**HEADERS, "If-None-Match": '"stale-etag"'},
    )

    assert changed.status_code == 200
    assert changed.content == JPEG_BYTES
    assert changed.headers["etag"] == first.headers["etag"]


def test_png_frames_get_their_own_etag(api) -> None:
    client, _ = api

    response = client.get(f"{BASE}/screenshot", headers=HEADERS)

    assert response.status_code == 200
    assert response.content == PNG_BYTES
    assert response.headers["etag"] == _etag(PNG_BYTES)
    # png 与 jpeg 的字节不同，ETag 也就不同。
    assert response.headers["etag"] != _etag(JPEG_BYTES)
