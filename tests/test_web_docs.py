"""The static docs page and the panel's connection dialog.

``src/web/guide.html`` is a single file with no build step, so these tests read
it as text: the tab markers, the API iframe, the captcha coverage and the
absence of external assets. The only request-level check builds the real app
and asserts ``GET /guide`` serves the file as HTML.
"""

import pathlib
import re

import pytest
from fastapi.testclient import TestClient

from src.api.app import create_app
from src.core.container import Container
from src.services.challenge import CHALLENGE_TYPES

WEB = pathlib.Path(__file__).resolve().parents[1] / "src" / "web"
GUIDE = (WEB / "guide.html").read_text(encoding="utf-8")
PANEL = (WEB / "index.html").read_text(encoding="utf-8")

TABS = ("api", "mcp", "ws", "captcha")


@pytest.fixture
def client(tmp_path, monkeypatch):
    # profiles.json / camoufox_data / logs are relative to the working directory.
    monkeypatch.chdir(tmp_path)
    return TestClient(create_app(Container()), base_url="http://127.0.0.1")


def _section(tab: str) -> str:
    """The markup of one guide tab, from its opening tag to the next section."""
    match = re.search(rf'<section id="tab-{tab}".*?(?=<section id="tab-|</main>)', GUIDE, re.S)
    assert match, f"guide.html has no tab-{tab} section"
    return match.group(0)


def test_guide_route_serves_html(client):
    response = client.get("/guide")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"


def test_guide_has_the_four_tabs_and_defaults_to_api():
    for tab in TABS:
        assert f'data-tab="{tab}"' in GUIDE
        assert f'id="tab-{tab}"' in GUIDE
    api = re.search(r'<section id="tab-api"([^>]*)>', GUIDE)
    assert api and "active" in api.group(1)
    # 切页签是前端切 DOM，不刷新：静态页里不该出现指向别处的导航。
    assert "location.reload" not in GUIDE


def test_api_tab_embeds_the_swagger_ui():
    section = _section("api")

    assert '<iframe src="/docs"' in section


def test_captcha_tab_names_every_challenge_type():
    section = _section("captcha")

    # 从代码动态取，避免新增/改名字面量后文档静默漂移。
    missing = [challenge for challenge in CHALLENGE_TYPES if challenge not in section]
    assert not missing, f"captcha tab does not mention: {missing}"
    assert len(CHALLENGE_TYPES) == 16


def test_guide_loads_no_external_assets():
    assert "<script src=" not in GUIDE
    assert '<link rel="stylesheet"' not in GUIDE
    assert "cdn." not in GUIDE
    # 字体与 iframe 都走同源路径。
    assert 'url("/assets/fonts/' in GUIDE


def test_panel_docs_link_points_at_the_guide():
    assert re.search(r'<a class="rail-link" href="/guide"[^>]*>', PANEL)
    assert 'href="/docs"' not in PANEL
    assert 'data-t="api_docs"' in PANEL


def test_panel_connection_dialog_has_both_tabs():
    dialog = re.search(r"async function openMcpGuide\(\).*?\n\}\n", PANEL, re.S)
    assert dialog, "openMcpGuide() not found in src/web/index.html"
    body = dialog.group(0)
    assert 't("conn_tab_mcp")' in body
    assert 't("conn_tab_ws")' in body
    # 两把键必须在 zh 与 en 里同时存在。
    assert PANEL.count("conn_tab_mcp:") == 2
    assert PANEL.count("conn_tab_ws:") == 2
