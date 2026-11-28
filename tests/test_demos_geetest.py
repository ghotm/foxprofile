"""GeeTest demo：Pillow 生成的滑块题、assets/verify 路由，以及页面选择器。

关键的「demo 真的可被求解器解」用纯函数证明：把后端生成的背景/拼图块直接喂给
``solvers/geetest_image.py``，断言 NCC 匹配与截图找缺口两条路径的误差 ≤5px。
选择器一律从 ``solvers/geetest.py`` 的常量/注入脚本里取，不凭印象写。
"""

from __future__ import annotations

import io
import pathlib

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from src.api import auth
from src.api.app import create_app
from src.api.routes import demos
from src.core.container import Container
from src.services.challenge.detect import detect_challenge_type, has_embedded_widget_markers
from src.services.challenge.solvers import geetest as geetest_solver
from src.services.challenge.solvers.geetest_image import find_geetest_notch, match_geetest_piece

PAGE = (
    pathlib.Path(__file__).resolve().parents[1] / "src" / "web" / "demos" / "geetest.html"
).read_text(encoding="utf-8")

TOLERANCE = 5


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    demos._reset()
    with TestClient(create_app(Container()), base_url="http://127.0.0.1") as test_client:
        yield test_client
    demos._reset()


def _decode(raw: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(raw))
    image.load()
    return image


def _entry(client, token: str) -> dict:
    return demos._challenges[token].data


def _challenge(client) -> tuple[dict, dict]:
    payload = client.post("/demos/geetest/challenge").json()
    return payload, _entry(client, payload["token"])


def test_challenge_returns_a_token_and_a_vertical_offset(client):
    challenge, data = _challenge(client)

    assert challenge["token"]
    assert isinstance(challenge["top"], int)
    assert 0 <= challenge["top"] <= demos.GEETEST_HEIGHT - demos.GEETEST_PIECE_SIZE
    assert data["top"] == challenge["top"]
    assert data["notch_x"] == data["answer"] + demos.GEETEST_PIECE_START_X


def test_challenge_images_are_decodable_pngs_at_the_css_size(client):
    _, data = _challenge(client)

    background = _decode(data["bg"])
    piece = _decode(data["piece"])

    # 背景按 CSS 像素原尺寸生成，页面不缩放，solver 的坐标才和图像像素同尺度。
    assert background.size == (demos.GEETEST_WIDTH, demos.GEETEST_HEIGHT)
    assert background.format == "PNG"
    # 拼图块必须带 alpha 通道（NCC 用它腐蚀掉抗锯齿外框）。
    assert piece.size == (demos.GEETEST_PIECE_SIZE, demos.GEETEST_PIECE_SIZE)
    assert piece.mode == "RGBA"


def test_assets_serve_the_two_pngs_without_cache(client):
    challenge, data = _challenge(client)
    token = challenge["token"]

    for kind, raw in (("bg", data["bg"]), ("piece", data["piece"])):
        response = client.get("/demos/geetest/assets", params={"token": token, "kind": kind})
        assert response.status_code == 200
        assert response.headers["content-type"] == "image/png"
        assert response.headers["cache-control"] == "no-store"
        assert response.content == raw


def test_assets_reject_unknown_kind_and_token(client):
    token = client.post("/demos/geetest/challenge").json()["token"]

    assert (
        client.get("/demos/geetest/assets", params={"token": token, "kind": "nope"}).status_code
        == 400
    )
    assert (
        client.get("/demos/geetest/assets", params={"token": "nope", "kind": "bg"}).status_code
        == 404
    )


def test_verify_accepts_the_expected_displacement(client):
    challenge, data = _challenge(client)

    response = client.post(
        "/demos/geetest/verify", json={"token": challenge["token"], "x": data["answer"]}
    )

    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_verify_allows_the_five_pixel_tolerance(client):
    challenge, data = _challenge(client)

    for delta in (-TOLERANCE, TOLERANCE):
        response = client.post(
            "/demos/geetest/verify",
            json={"token": challenge["token"], "x": data["answer"] + delta},
        )
        assert response.status_code == 200


def test_verify_rejects_a_wrong_displacement(client):
    challenge, data = _challenge(client)

    response = client.post(
        "/demos/geetest/verify",
        json={"token": challenge["token"], "x": data["answer"] + TOLERANCE + 1},
    )

    assert response.status_code == 400
    assert "偏差" in response.json()["detail"]


def test_unknown_token_is_404(client):
    response = client.post("/demos/geetest/verify", json={"token": "nope", "x": 1})

    assert response.status_code == 404


def test_expired_token_is_404(client, monkeypatch):
    challenge, data = _challenge(client)
    monkeypatch.setattr(demos, "_MAX_TTL_SECONDS", -1)

    response = client.post(
        "/demos/geetest/verify", json={"token": challenge["token"], "x": data["answer"]}
    )

    assert response.status_code == 404


def test_entry_cap_evicts_the_oldest_challenge(client, monkeypatch):
    monkeypatch.setattr(demos, "_MAX_ENTRIES", 2)
    tokens = [client.post("/demos/geetest/challenge").json()["token"] for _ in range(3)]

    assert (
        client.get("/demos/geetest/assets", params={"token": tokens[0], "kind": "bg"}).status_code
        == 404
    )
    assert (
        client.get("/demos/geetest/assets", params={"token": tokens[2], "kind": "bg"}).status_code
        == 200
    )


def test_generated_images_are_solvable_by_the_real_image_solver(client):
    """数学证明：demo 图喂给求解器的两条路径，定位误差都在 5px 内。"""
    for _ in range(5):
        _, data = _challenge(client)
        background = _decode(data["bg"]).convert("RGBA")
        piece = _decode(data["piece"]).convert("RGBA")

        matched = match_geetest_piece(background, piece, data["top"])
        assert matched is not None
        assert abs(matched - data["notch_x"]) <= TOLERANCE

        notch = find_geetest_notch(background, piece.width / 2)
        assert notch is not None
        assert abs(notch - data["notch_x"]) <= TOLERANCE


def test_page_is_served_without_a_token(client, monkeypatch):
    monkeypatch.setattr(auth, "API_TOKEN", "t" * 32)

    response = client.get("/demos/geetest")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"


def test_page_html_hits_the_embedded_geetest_channel():
    # GeeTest 没有独立 ChallengeType：静态 HTML 必须带 embedded 预筛的标记。
    assert detect_challenge_type(PAGE) == "none"
    assert has_embedded_widget_markers(PAGE) is True


def test_page_provides_every_selector_the_solver_reads():
    for selector in ("geetest_bg", ".geetest_slice"):
        assert selector.strip(".") in PAGE
    # 取图探针点名要 .geetest_bg / .geetest_slice_bg。
    assert ".geetest_bg" in geetest_solver._IMAGES_JS
    assert ".geetest_slice_bg" in geetest_solver._IMAGES_JS
    assert "geetest_slice_bg" in PAGE
    # 手柄/轨道/刷新/失败提示/成功节点。
    for token in ("geetest_slider", "geetest_btn", "geetest_refresh", "geetest_result_tips"):
        assert (
            token
            in geetest_solver.HANDLE
            + geetest_solver.TRACK
            + geetest_solver.REFRESH
            + geetest_solver.RESULT_TIPS
        )
        assert token in PAGE
    assert ".geetest_captcha.geetest_lock_success" in geetest_solver.SUCCESS
    assert "geetest_captcha" in PAGE
    assert "geetest_lock_success" in PAGE


def test_page_handle_carries_the_solver_drag_selector():
    """v3 手柄选择器是 ``DRAG_HANDLE_V3``；demo 的手柄必须命中它，否则拖动永远找不到手柄。"""
    assert "geetest_slider_button" in geetest_solver.DRAG_HANDLE_V3
    assert 'class="geetest_btn geetest_slider_button"' in PAGE
    # 拖动 JS 仍按 id 取手柄，加类名不影响现有交互。
    assert 'document.getElementById("gt-handle")' in PAGE


def test_page_keeps_the_geometry_the_solver_assumes():
    # 求解器的轨道比例是 (轨道宽-手柄宽)/(背景宽-块宽)，页面必须给出同样的数字。
    assert demos.GEETEST_TRACK_WIDTH - demos.GEETEST_HANDLE_WIDTH == (
        demos.GEETEST_WIDTH - demos.GEETEST_PIECE_SIZE
    )
    assert f"width: {demos.GEETEST_WIDTH}px; height: {demos.GEETEST_HEIGHT}px" in PAGE
    assert f"width: {demos.GEETEST_PIECE_SIZE}px; height: {demos.GEETEST_PIECE_SIZE}px" in PAGE
    assert f"left: {demos.GEETEST_PIECE_START_X}px" in PAGE
    assert f"width: {demos.GEETEST_TRACK_WIDTH}px" in PAGE
    assert f"width: {demos.GEETEST_HANDLE_WIDTH}px" in PAGE
    # 图片 URL 指向 assets 路由（solver 走 CSS background-image 读取路径）。
    assert "/demos/geetest/assets?kind=" in PAGE
