"""``/demos`` 索引页与三个静态入口：可访问、无 token、无外部资源。"""

from __future__ import annotations

import pathlib

import pytest
from fastapi.testclient import TestClient

from src.api import auth
from src.api.app import create_app
from src.core.container import Container

WEB = pathlib.Path(__file__).resolve().parents[1] / "src" / "web"
INDEX = (WEB / "demos" / "index.html").read_text(encoding="utf-8")
GUIDE = (WEB / "guide.html").read_text(encoding="utf-8")

DEMOS = ("/demos/altcha", "/demos/friendly", "/demos/geetest", "/demos/shumei")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with TestClient(create_app(Container()), base_url="http://127.0.0.1") as test_client:
        yield test_client


def test_index_is_served_as_html(client):
    response = client.get("/demos")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"


def test_index_links_all_four_demos(client):
    body = client.get("/demos").text

    for path in DEMOS:
        assert f'href="{path}"' in body, f"索引页缺少 {path} 的链接"
    # 四个 demo 都已交付，不该再出现「待建」占位。
    assert "待建" not in body
    assert body.count("可用") == len(DEMOS)


def test_index_explains_each_demo():
    for phrase in ("验证什么", "怎么用", "限制"):
        assert phrase in INDEX
    for name in ("ALTCHA", "Friendly", "GeeTest", "数美"):
        assert name in INDEX


def test_demo_pages_are_served_and_need_no_token(client, monkeypatch):
    monkeypatch.setattr(auth, "API_TOKEN", "t" * 32)

    for path in ("/demos", *DEMOS):
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.headers["content-type"].startswith("text/html")


def test_pages_do_not_load_external_assets():
    for page in (
        INDEX,
        (WEB / "demos" / "altcha.html").read_text(encoding="utf-8"),
        (WEB / "demos" / "friendly.html").read_text(encoding="utf-8"),
        (WEB / "demos" / "geetest.html").read_text(encoding="utf-8"),
        (WEB / "demos" / "shumei.html").read_text(encoding="utf-8"),
    ):
        assert "<script src=" not in page
        assert '<link rel="stylesheet"' not in page
        assert "https://" not in page


def test_guide_mentions_every_demo_entry():
    for path in ("/demos", *DEMOS):
        assert path in GUIDE, f"guide 验证码页签没有提到 {path}"
    assert "简化协议" in GUIDE
    assert "libpowsolve" in GUIDE
    assert "mode-spatial_select" in GUIDE


def test_guide_adds_the_fourth_section():
    assert "四、可复现的真机验证（本地 demo）" in GUIDE
    assert "handle_challenge=true" in GUIDE
