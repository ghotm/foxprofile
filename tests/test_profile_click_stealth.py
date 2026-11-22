"""per-profile 的 click_stealth 开关：模型默认值、落盘、归一化与 API 透传。"""

import json

import pytest
from fastapi.testclient import TestClient

from src.api.app import create_app
from src.core.container import Container
from src.models.profile import Profile
from src.services.profile.manager import ProfileManager


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    # profiles.json 与 camoufox_data/ 都相对工作目录。
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_click_stealth_defaults_to_false():
    assert Profile(name="p").click_stealth is False


def test_click_stealth_can_be_enabled():
    assert Profile(name="p", click_stealth=True).click_stealth is True


def test_add_profile_saves_click_stealth(workdir):
    ProfileManager().add_profile("p", "", "windows", click_stealth=True)

    reloaded = ProfileManager()
    assert reloaded.profiles["p"].click_stealth is True
    saved = json.loads((workdir / "profiles.json").read_text(encoding="utf-8"))
    assert saved["p"]["click_stealth"] is True


def test_update_profile_changes_click_stealth(workdir):
    pm = ProfileManager()
    pm.add_profile("p", "", "windows")
    assert pm.profiles["p"].click_stealth is False

    assert pm.update_profile("p", "p", "", "windows", click_stealth=True) is True
    assert pm.profiles["p"].click_stealth is True
    assert ProfileManager().profiles["p"].click_stealth is True


def test_clean_data_normalises_missing_none_and_truthy_values(workdir):
    data = {
        "missing": {"name": "missing", "os_type": "windows"},
        "none": {"name": "none", "os_type": "windows", "click_stealth": None},
        "string": {"name": "string", "os_type": "windows", "click_stealth": "1"},
        "number": {"name": "number", "os_type": "windows", "click_stealth": 1},
    }
    (workdir / "profiles.json").write_text(json.dumps(data), encoding="utf-8")

    profiles = ProfileManager().profiles
    assert profiles["missing"].click_stealth is False
    assert profiles["none"].click_stealth is False
    assert profiles["string"].click_stealth is True
    assert profiles["number"].click_stealth is True


@pytest.fixture
def client(workdir):
    # 没有 token 的 API 只接受 loopback Host 头。
    return TestClient(create_app(Container()), base_url="http://127.0.0.1")


def test_create_profile_returns_click_stealth(client):
    response = client.post("/api/v1/profiles", json={"name": "api1", "click_stealth": True})

    assert response.status_code == 201
    assert response.json()["click_stealth"] is True


def test_create_profile_defaults_click_stealth_to_false(client):
    response = client.post("/api/v1/profiles", json={"name": "api2"})

    assert response.status_code == 201
    assert response.json()["click_stealth"] is False


def test_patch_profile_changes_click_stealth(client):
    assert client.post("/api/v1/profiles", json={"name": "api3"}).status_code == 201

    response = client.patch("/api/v1/profiles/api3", json={"click_stealth": True})

    assert response.status_code == 200
    assert response.json()["click_stealth"] is True
    assert client.get("/api/v1/profiles/api3").json()["click_stealth"] is True
