"""数美 demo：Pillow 生成的点选题、challenge/verify 路由，以及页面选择器。

关键证明：后端生成的图 + 提示语直接喂给 ``analyze_click_captcha``，断言它点中的
bbox 中心与后端记录的答案 bbox 中心偏差 ≤5px——这就是「demo 真的可被求解器解」。
"""

from __future__ import annotations

import base64
import io
import pathlib

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from src.api import auth
from src.api.app import create_app
from src.api.routes import demos
from src.core.container import Container
from src.services.challenge.detect import detect_challenge_type
from src.services.challenge.solvers import shumei as shumei_solver
from src.services.challenge.solvers.shumei_image import analyze_click_captcha, detect_target_color

PAGE = (
    pathlib.Path(__file__).resolve().parents[1] / "src" / "web" / "demos" / "shumei.html"
).read_text(encoding="utf-8")

TOLERANCE = 5


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    demos._reset()
    with TestClient(create_app(Container()), base_url="http://127.0.0.1") as test_client:
        yield test_client
    demos._reset()


def _entry(client, token: str) -> dict:
    return demos._challenges[token].data


def _challenge(client) -> tuple[dict, dict]:
    payload = client.get("/demos/shumei/challenge").json()
    return payload, _entry(client, payload["token"])


def _decode(payload: dict) -> Image.Image:
    prefix = "data:image/png;base64,"
    assert payload["image"].startswith(prefix)
    raw = base64.b64decode(payload["image"][len(prefix) :])
    image = Image.open(io.BytesIO(raw))
    image.load()
    return image


def _center(box: tuple[int, int, int, int]) -> tuple[float, float]:
    left, top, right, bottom = box
    return ((left + right) / 2, (top + bottom) / 2)


def test_challenge_carries_a_prompt_and_a_decodable_png(client):
    payload, data = _challenge(client)

    assert payload["token"]
    assert payload["width"] == demos.SHUMEI_WIDTH
    assert payload["height"] == demos.SHUMEI_HEIGHT
    assert "最小" in payload["prompt"]
    assert payload["prompt"] == data["prompt"]
    assert data["target"] in demos.SHUMEI_COLORS

    image = _decode(payload)
    assert image.size == (demos.SHUMEI_WIDTH, demos.SHUMEI_HEIGHT)
    assert image.format == "PNG"


def test_prompt_names_exactly_one_color_group(client):
    seen: set[str] = set()
    for _ in range(20):
        payload, data = _challenge(client)
        # 提示语必须只命中一个颜色组，否则 solver 会直接放弃。
        assert detect_target_color(payload["prompt"]) == data["target"]
        seen.add(data["target"])

    assert seen == set(demos.SHUMEI_COLORS)


def test_target_box_is_the_smallest_blob_of_its_color(client):
    for _ in range(10):
        _, data = _challenge(client)
        target_box = data["box"]
        target_side = target_box[2] - target_box[0]
        # 目标色里还有一个更大的块（30-34px），答案块明显更小。
        assert target_side <= 22

        image = Image.open(io.BytesIO(data["png"])).convert("RGB")
        found = analyze_click_captcha(image, data["prompt"])
        assert found is not None
        assert found.color == data["target"]
        # 面积最小的那块就是答案块：求解器拿到的 bbox 中心与答案中心一致。
        cx, cy = _center(target_box)
        assert abs(found.bx - cx) <= TOLERANCE
        assert abs(found.by - cy) <= TOLERANCE


def test_verify_accepts_a_click_inside_the_target_box(client):
    payload, data = _challenge(client)
    left, top, right, bottom = data["box"]

    for x, y in (_center(data["box"]), (left, top), (right, bottom)):
        response = client.post(
            "/demos/shumei/verify",
            json={"token": payload["token"], "x": x, "y": y},
        )
        assert response.status_code == 200
        assert response.json() == {"ok": True}


def test_verify_rejects_a_click_outside_the_target_box(client):
    payload, _ = _challenge(client)

    response = client.post("/demos/shumei/verify", json={"token": payload["token"], "x": 1, "y": 1})

    assert response.status_code == 400
    assert "目标色块" in response.json()["detail"]


def test_unknown_token_is_404(client):
    response = client.post("/demos/shumei/verify", json={"token": "nope", "x": 10, "y": 10})

    assert response.status_code == 404


def test_expired_token_is_404(client, monkeypatch):
    payload, data = _challenge(client)
    monkeypatch.setattr(demos, "_MAX_TTL_SECONDS", -1)
    x, y = _center(data["box"])

    response = client.post("/demos/shumei/verify", json={"token": payload["token"], "x": x, "y": y})

    assert response.status_code == 404


def test_entry_cap_evicts_the_oldest_challenge(client, monkeypatch):
    monkeypatch.setattr(demos, "_MAX_ENTRIES", 2)
    tokens = [client.get("/demos/shumei/challenge").json()["token"] for _ in range(3)]

    assert (
        client.post("/demos/shumei/verify", json={"token": tokens[0], "x": 1, "y": 1}).status_code
        == 404
    )
    assert (
        client.post("/demos/shumei/verify", json={"token": tokens[2], "x": 1, "y": 1}).status_code
        == 400
    )


def test_generated_image_is_solvable_by_the_real_image_solver(client):
    """数学证明：demo 图喂给 analyze_click_captcha，bbox 中心误差 ≤5px。"""
    for _ in range(5):
        payload, data = _challenge(client)
        image = _decode(payload).convert("RGB")

        found = analyze_click_captcha(image, payload["prompt"])
        assert found is not None
        cx, cy = _center(data["box"])
        assert abs(found.bx - cx) <= TOLERANCE
        assert abs(found.by - cy) <= TOLERANCE


def test_page_is_detected_as_shumei():
    assert detect_challenge_type(PAGE) == "shumei"


def test_page_provides_every_selector_the_solver_reads():
    assert "shumei_captcha_wrapper" in shumei_solver.WIDGET
    assert "mode-spatial_select" in shumei_solver.SPATIAL_MODE
    assert "shumei_captcha_loaded_img_bg" in shumei_solver.IMAGE
    assert "shumei_captcha_slide_tips" in shumei_solver.PROMPT
    assert "shumei_captcha_slide_wrapper" in shumei_solver.SUCCESS
    assert "select_success" in shumei_solver.SUCCESS

    for token in (
        "shumei_captcha_wrapper",
        "mode-spatial_select",
        "shumei_captcha_loaded_img_bg",
        "shumei_captcha_slide_tips",
        "shumei_captcha_slide_wrapper",
        "select_success",
    ):
        assert token in PAGE

    # 成功态加在同一个 root 内、id 不变（求解器会核对 root.id）。
    assert 'id="shumei-widget"' in PAGE
    assert 'panel.classList.add("select_success")' in PAGE


def test_page_does_not_scale_the_challenge_image():
    # CSS 尺寸 = 解码尺寸，求解器的「图像像素 → CSS 像素」换算才是 1:1。
    assert f'width="{demos.SHUMEI_WIDTH}"' in PAGE
    assert f'height="{demos.SHUMEI_HEIGHT}"' in PAGE
    assert f"width: {demos.SHUMEI_WIDTH}px" in PAGE
    assert f"height: {demos.SHUMEI_HEIGHT}px" in PAGE


def test_page_is_served_without_a_token(client, monkeypatch):
    monkeypatch.setattr(auth, "API_TOKEN", "t" * 32)

    response = client.get("/demos/shumei")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"
