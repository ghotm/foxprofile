"""ALTCHA demo：真实可复现的挑战/验签，以及页面是否满足求解器的选择器。

断言里的选择器不是凭印象写的：``_STATE_JS`` / ``_VERIFY_JS`` 是
``solvers/altcha.py`` 真正注入页面的脚本，先从它们取出字符串，再核对 demo 页
确实提供了对应元素。
"""

from __future__ import annotations

import base64
import hashlib
import json
import pathlib
import re

import pytest
from fastapi.testclient import TestClient

from src.api import auth
from src.api.app import create_app
from src.api.routes import demos
from src.core.container import Container
from src.services.challenge.detect import detect_challenge_type
from src.services.challenge.pow.altcha import build_altcha_proof
from src.services.challenge.solvers import altcha as altcha_solver

PAGE = (
    pathlib.Path(__file__).resolve().parents[1] / "src" / "web" / "demos" / "altcha.html"
).read_text(encoding="utf-8")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    demos._reset()
    with TestClient(create_app(Container()), base_url="http://127.0.0.1") as test_client:
        yield test_client
    demos._reset()


def _matches(challenge: dict, number: int) -> bool:
    text = challenge["salt"] + str(number)
    return hashlib.sha256(text.encode()).hexdigest().startswith(challenge["challenge"])


def _solve(challenge: dict) -> int:
    """后端自己的挑战必须可解：每个挑战都花不到 ~256 次尝试。"""
    for number in range(challenge["maxnumber"] + 1):
        if _matches(challenge, number):
            return number
    raise AssertionError("demo 挑战在 maxnumber 内无解")


def _wrong_number(challenge: dict) -> int:
    for number in range(challenge["maxnumber"] + 1):
        if not _matches(challenge, number):
            return number
    raise AssertionError("找不到一个不满足难度的 number")


def _envelope(challenge: dict, number: int) -> str:
    # 与 build_altcha_proof 的键/顺序一致；用它同时验证两边的契约没漂移。
    return build_altcha_proof(
        algorithm=challenge["algorithm"],
        challenge=challenge["challenge"],
        salt=challenge["salt"],
        signature=challenge["signature"],
        number=number,
        took_ms=12,
    )


def test_challenge_has_the_expected_shape_and_is_solvable(client):
    response = client.post("/demos/altcha/challenge")

    assert response.status_code == 200
    challenge = response.json()
    assert challenge["algorithm"] == "SHA-256"
    assert challenge["challenge"] == "00"
    assert challenge["maxnumber"] == 65_536
    assert re.fullmatch(r"[0-9a-f]+", challenge["salt"])
    assert re.fullmatch(r"[0-9a-f]+", challenge["signature"])
    assert challenge["token"]
    # 难度真的只有 2 个十六进制字符：后端自己能立刻算出来。
    assert _solve(challenge) >= 0


def test_verify_accepts_a_correct_proof(client):
    challenge = client.post("/demos/altcha/challenge").json()
    payload = _envelope(challenge, _solve(challenge))

    response = client.post(
        "/demos/altcha/verify", json={"token": challenge["token"], "payload": payload}
    )

    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_tampered_number_is_rejected(client):
    challenge = client.post("/demos/altcha/challenge").json()
    payload = _envelope(challenge, _wrong_number(challenge))

    response = client.post(
        "/demos/altcha/verify", json={"token": challenge["token"], "payload": payload}
    )

    assert response.status_code == 400
    assert "哈希" in response.json()["detail"]


def test_swapped_salt_is_rejected(client):
    challenge = client.post("/demos/altcha/challenge").json()
    envelope = json.loads(base64.b64decode(_envelope(challenge, _solve(challenge))))
    envelope["salt"] = "ff" * 16
    tampered = base64.b64encode(json.dumps(envelope).encode()).decode()

    response = client.post(
        "/demos/altcha/verify", json={"token": challenge["token"], "payload": tampered}
    )

    assert response.status_code == 400
    assert "salt" in response.json()["detail"]


def test_unknown_token_is_404(client):
    challenge = client.post("/demos/altcha/challenge").json()
    payload = _envelope(challenge, _solve(challenge))

    response = client.post("/demos/altcha/verify", json={"token": "nope", "payload": payload})

    assert response.status_code == 404


def test_expired_token_is_404(client, monkeypatch):
    monkeypatch.setattr(demos, "_MAX_TTL_SECONDS", -1)
    challenge = client.post("/demos/altcha/challenge").json()
    payload = _envelope(challenge, _solve(challenge))

    response = client.post(
        "/demos/altcha/verify", json={"token": challenge["token"], "payload": payload}
    )

    assert response.status_code == 404


def test_garbage_payload_is_400_not_500(client):
    challenge = client.post("/demos/altcha/challenge").json()

    response = client.post(
        "/demos/altcha/verify", json={"token": challenge["token"], "payload": "not-base64!"}
    )

    assert response.status_code == 400


def test_page_is_served_without_a_token(client, monkeypatch):
    monkeypatch.setattr(auth, "API_TOKEN", "t" * 32)

    response = client.get("/demos/altcha")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"


def test_page_html_is_detected_as_altcha():
    # 检测层读的是服务端返回的静态 HTML，不执行 JS：页面里必须有这些标记。
    assert detect_challenge_type(PAGE) == "altcha"


def test_page_provides_the_selectors_the_solver_reads():
    state_js = altcha_solver._STATE_JS
    verify_js = altcha_solver._VERIFY_JS

    # 求解器真正查找的元素/方法。
    assert "altcha-widget" in state_js
    assert 'input[name^="altcha"]' in state_js
    assert "getState" in state_js
    assert "widget.verify" in verify_js

    assert "<altcha-widget" in PAGE
    assert re.search(r'<input[^>]*name="altcha"', PAGE)
    assert "getState()" in PAGE
    assert "verify()" in PAGE
    # 缺 getState 时的回退路径：state / data-state 属性。
    assert '"state"' in PAGE or "'state'" in PAGE


def test_page_envelope_keys_come_from_the_real_builder():
    sample = json.loads(
        base64.b64decode(
            build_altcha_proof(
                algorithm="SHA-256",
                challenge="00",
                salt="ab" * 8,
                signature="cd" * 8,
                number=1,
                took_ms=2,
            )
        )
    )

    for key in sample:
        assert f"{key}:" in PAGE, f"demo 页面没有写 envelope 键 {key!r}"
