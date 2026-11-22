import json

import pytest
from fastapi.testclient import TestClient

from src.api import auth
from src.api.app import create_app
from src.core import config as config_mod
from src.core.container import Container

TOKEN = "t" * 32


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config_mod, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    container = Container()
    with TestClient(create_app(container), base_url="http://127.0.0.1") as client:
        yield client, container, tmp_path / "settings.json"


def test_get_returns_the_default(api):
    client, _, _ = api

    response = client.get("/api/v1/settings")

    assert response.status_code == 200
    assert response.json() == {"idle_release_minutes": 60}


def test_patch_changes_the_value_and_persists_it(api):
    client, container, path = api

    patched = client.patch("/api/v1/settings", json={"idle_release_minutes": 15})

    assert patched.status_code == 200
    assert patched.json() == {"idle_release_minutes": 15}
    assert client.get("/api/v1/settings").json() == {"idle_release_minutes": 15}
    assert container.settings.idle_release_minutes == 15
    assert json.loads(path.read_text(encoding="utf-8")) == {"idle_release_minutes": 15}


def test_zero_can_be_saved(api):
    client, _, _ = api

    assert client.patch("/api/v1/settings", json={"idle_release_minutes": 0}).status_code == 200
    assert client.get("/api/v1/settings").json() == {"idle_release_minutes": 0}


@pytest.mark.parametrize("value", [-1, 1441])
def test_out_of_range_is_a_validation_error(api, value):
    client, _, _ = api

    response = client.patch("/api/v1/settings", json={"idle_release_minutes": value})

    assert response.status_code == 422
    assert client.get("/api/v1/settings").json() == {"idle_release_minutes": 60}


def test_missing_field_is_a_validation_error(api):
    client, _, _ = api

    assert client.patch("/api/v1/settings", json={}).status_code == 422


def test_the_settings_route_requires_the_token(api, monkeypatch):
    client, _, _ = api
    monkeypatch.setattr(auth, "API_TOKEN", TOKEN)

    assert client.get("/api/v1/settings").status_code == 401
    assert client.patch("/api/v1/settings", json={"idle_release_minutes": 5}).status_code == 401

    headers = {"Authorization": f"Bearer {TOKEN}"}
    assert client.get("/api/v1/settings", headers=headers).status_code == 200
    response = client.patch(
        "/api/v1/settings", json={"idle_release_minutes": 5}, headers=headers
    )
    assert response.status_code == 200
