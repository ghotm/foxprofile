"""Friendly demo：简化 PoW 的挑战/验签，以及两条 driver 入口是否都在页面里。

不启动浏览器：页面只做文本断言，选择器取自 ``solvers/friendly.py`` 的常量与注入
脚本，避免 demo 和求解器各写一套字符串。
"""

from __future__ import annotations

import base64
import hashlib
import pathlib

import pytest
from fastapi.testclient import TestClient

from src.api.app import create_app
from src.api.routes import demos
from src.core.container import Container
from src.services.challenge.detect import detect_challenge_type
from src.services.challenge.solvers import friendly as friendly_solver

PAGE = (
    pathlib.Path(__file__).resolve().parents[1] / "src" / "web" / "demos" / "friendly.html"
).read_text(encoding="utf-8")

SOLVE_LIMIT = 2_000_000


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    demos._reset()
    with TestClient(create_app(Container()), base_url="http://127.0.0.1") as test_client:
        yield test_client
    demos._reset()


def _leading_zero_bits(digest: bytes, bits: int) -> bool:
    full_bytes, rest_bits = divmod(bits, 8)
    if any(byte != 0 for byte in digest[:full_bytes]):
        return False
    return not (rest_bits and digest[full_bytes] >> (8 - rest_bits) != 0)


def _digest(puzzle: str, nonce: int) -> bytes:
    return hashlib.sha256(f"{puzzle}:{nonce}".encode()).digest()


def _solve(puzzle: str, difficulty: int) -> int:
    for nonce in range(SOLVE_LIMIT):
        if _leading_zero_bits(_digest(puzzle, nonce), difficulty):
            return nonce
    raise AssertionError("demo 挑战在 200 万次内无解")


def _wrong_nonce(puzzle: str, difficulty: int) -> int:
    for nonce in range(SOLVE_LIMIT):
        if not _leading_zero_bits(_digest(puzzle, nonce), difficulty):
            return nonce
    raise AssertionError("找不到不满足难度的 nonce")


def _response(puzzle: str, nonce: int) -> str:
    return base64.b64encode(f"{puzzle}:{nonce}".encode()).decode()


def test_challenge_has_the_expected_shape(client):
    response = client.post("/demos/friendly/challenge")

    assert response.status_code == 200
    challenge = response.json()
    assert challenge["difficulty"] == 12
    assert len(challenge["puzzle"]) == 32
    assert all(char in "0123456789abcdef" for char in challenge["puzzle"])
    assert challenge["token"]
    # 12 个前导零比特，期望约 4096 次；测试自己也能在毫秒级算完。
    assert _solve(challenge["puzzle"], challenge["difficulty"]) >= 0


def test_verify_accepts_a_correct_response(client):
    challenge = client.post("/demos/friendly/challenge").json()
    nonce = _solve(challenge["puzzle"], challenge["difficulty"])

    response = client.post(
        "/demos/friendly/verify",
        json={"token": challenge["token"], "response": _response(challenge["puzzle"], nonce)},
    )

    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_wrong_nonce_is_rejected(client):
    challenge = client.post("/demos/friendly/challenge").json()
    nonce = _wrong_nonce(challenge["puzzle"], challenge["difficulty"])

    response = client.post(
        "/demos/friendly/verify",
        json={"token": challenge["token"], "response": _response(challenge["puzzle"], nonce)},
    )

    assert response.status_code == 400
    assert "前导零" in response.json()["detail"]


def test_swapped_puzzle_is_rejected(client):
    challenge = client.post("/demos/friendly/challenge").json()
    nonce = _solve(challenge["puzzle"], challenge["difficulty"])

    response = client.post(
        "/demos/friendly/verify",
        json={"token": challenge["token"], "response": _response("ab" * 16, nonce)},
    )

    assert response.status_code == 400
    assert "puzzle" in response.json()["detail"]


def test_unknown_token_is_404(client):
    challenge = client.post("/demos/friendly/challenge").json()
    nonce = _solve(challenge["puzzle"], challenge["difficulty"])

    response = client.post(
        "/demos/friendly/verify",
        json={"token": "nope", "response": _response(challenge["puzzle"], nonce)},
    )

    assert response.status_code == 404


def test_garbage_response_is_400_not_500(client):
    challenge = client.post("/demos/friendly/challenge").json()

    response = client.post(
        "/demos/friendly/verify", json={"token": challenge["token"], "response": "!!!"}
    )

    assert response.status_code == 400


def test_page_html_is_detected_as_friendly():
    assert detect_challenge_type(PAGE) == "friendly-captcha"


def test_page_provides_both_driver_entries_and_the_token_field():
    assert "frc-captcha" in friendly_solver._WIDGET_SELECTOR
    assert ".frc-button" in friendly_solver._LEGACY_CONTROL_SELECTOR
    assert 'input[name="frc-captcha-response"]' in friendly_solver._SOLUTION_SELECTOR
    assert "frcWidget" in friendly_solver._START_JS
    assert "start" in friendly_solver._START_JS

    # v2 入口：挂载节点可挂 frcWidget.start()。
    assert 'class="frc-captcha"' in PAGE
    assert "frcWidget" in PAGE
    assert "start:" in PAGE
    assert "getState" in PAGE
    assert "getResponse" in PAGE
    # v1 / legacy 入口：同一挂载点里的 .frc-button。
    assert 'class="frc-button"' in PAGE
    assert "?mode=legacy" in PAGE
    # token 字段与长度判据（值 > 20、不以 "." 开头）。
    assert 'name="frc-captcha-response"' in PAGE


def test_page_states_that_the_protocol_is_simplified():
    assert "简化协议" in PAGE
    assert "只验证 driver 路径" in PAGE
    assert "libpowsolve" in PAGE
    assert "provider frame" in PAGE
