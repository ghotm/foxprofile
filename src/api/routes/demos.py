"""自建的真机验证 demo：静态页 + 最小后端。

公开 demo 站经常改版或失效（ALTCHA 官方 demo 已经没有 widget、CAP demo 后端
不通、GeeTest 只剩 adaptive demo），所以由服务自己发挑战、自己验签，让
``src/services/challenge/`` 的求解器能在本机或部署实例上完整复现。

与其它 ``/api/v1`` 路由不同，这条 router **不挂 token 依赖**：它和 ``/guide``
一样只是测试页，不读写任何 profile 数据。挑战状态只存在进程内存里，重启即丢。

本批实现 ALTCHA 与 Friendly 两组；GeeTest 与数美的路由预留在文件末尾的注释里，
由下一批补齐。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import pathlib
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

router = APIRouter(prefix="/demos", tags=["demos"])

_WEB = pathlib.Path(__file__).resolve().parents[2] / "web" / "demos"

# 挑战状态的存活时间与条目上限：demo 只需撑过一次浏览器交互，过期就丢，
# 上限防止有人反复 POST /challenge 把内存撑大。
_MAX_TTL_SECONDS = 300
_MAX_ENTRIES = 256

# ALTCHA：2 个十六进制字符的前缀难度，期望约 256 次尝试，WebCrypto 秒解。
ALTCHA_MAXNUMBER = 65_536
ALTCHA_DIFFICULTY_HEX_CHARS = 2

# Friendly：12 个前导零比特（不是 12 个十六进制字符，否则不可能算完），
# 期望约 4096 次尝试。
FRIENDLY_DIFFICULTY_BITS = 12

# 单字段长度上限，挡住明显畸形的请求，不做业务语义判断。
_MAX_TOKEN_CHARS = 128
_MAX_PAYLOAD_CHARS = 16_384
_MAX_RESPONSE_CHARS = 8_192
_MAX_NONCE_DIGITS = 32


@dataclass(frozen=True)
class _Challenge:
    """一条已签发的挑战；``kind`` 防止拿 ALTCHA 的 token 去验 Friendly。"""

    kind: str
    created: float
    data: dict[str, Any]


_lock = threading.Lock()
_challenges: dict[str, _Challenge] = {}


def _reset() -> None:
    """清空全部挑战（测试用）。"""
    with _lock:
        _challenges.clear()


def _purge_locked(now: float) -> None:
    """丢掉过期条目；调用方必须已经持有 ``_lock``。"""
    expired = [
        token for token, entry in _challenges.items() if now - entry.created > _MAX_TTL_SECONDS
    ]
    for token in expired:
        _challenges.pop(token, None)


def _store(kind: str, data: dict[str, Any]) -> str:
    """登记一条挑战并返回 token；超过条目上限时淘汰最旧的一条。"""
    token = secrets.token_hex(16)
    now = time.monotonic()
    with _lock:
        _purge_locked(now)
        if len(_challenges) >= _MAX_ENTRIES:
            oldest = min(_challenges, key=lambda key: _challenges[key].created)
            _challenges.pop(oldest, None)
        _challenges[token] = _Challenge(kind=kind, created=now, data=dict(data))
    return token


def _take(token: str, kind: str) -> dict[str, Any]:
    """取出 token 对应的挑战；未知、过期或类型不符一律 404。"""
    now = time.monotonic()
    with _lock:
        _purge_locked(now)
        entry = _challenges.get(token)
        if entry is None or entry.kind != kind:
            raise HTTPException(status_code=404, detail="未知或已过期的挑战 token")
        return dict(entry.data)


def _page(name: str) -> FileResponse:
    """返回 demo 静态页；页面和 ``/guide`` 一样不允许缓存。"""
    path = _WEB / name
    if not path.is_file():
        raise HTTPException(status_code=404, detail="demo 页面不存在")
    return FileResponse(
        path, media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-store"}
    )


# --------------------------------------------------------------------------- #
# ALTCHA
# --------------------------------------------------------------------------- #


class AltchaVerifyRequest(BaseModel):
    token: str = Field(min_length=1, max_length=_MAX_TOKEN_CHARS)
    # 页面写进 input[name="altcha"] 的值：base64(JSON 证明 envelope)。
    payload: str = Field(min_length=1, max_length=_MAX_PAYLOAD_CHARS)


def _decode_base64_json(payload: str) -> dict[str, Any]:
    """解 base64(JSON 对象)；任何解码/解析失败都翻成 400。"""
    try:
        raw = base64.b64decode(payload, validate=True)
        value = json.loads(raw.decode("utf-8"))
    except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=400, detail="证明不是合法的 base64 JSON") from exc
    if not isinstance(value, dict):
        raise HTTPException(status_code=400, detail="证明必须是一个 JSON 对象")
    return value


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@router.post("/altcha/challenge")
def altcha_challenge() -> dict[str, Any]:
    """签发一个 ALTCHA v1 形态的挑战（SHA-256 前缀难度）。"""
    data = {
        "algorithm": "SHA-256",
        "challenge": "0" * ALTCHA_DIFFICULTY_HEX_CHARS,
        "salt": secrets.token_hex(16),
        "signature": secrets.token_hex(16),
        "maxnumber": ALTCHA_MAXNUMBER,
    }
    token = _store("altcha", data)
    # token 不在官方响应里，是 demo 自己加的：verify 靠它找回签发的
    # salt/signature，envelope 的键保持与 build_altcha_proof 一致。
    return {**data, "token": token}


@router.post("/altcha/verify")
def altcha_verify(body: AltchaVerifyRequest) -> dict[str, bool]:
    """重算哈希并核对签发字段；不通过一律 400 且说明原因。"""
    expected = _take(body.token, "altcha")
    envelope = _decode_base64_json(body.payload)

    if envelope.get("algorithm") != expected["algorithm"]:
        raise HTTPException(status_code=400, detail="algorithm 必须是签发时的 SHA-256")
    for field in ("challenge", "salt", "signature"):
        if envelope.get(field) != expected[field]:
            raise HTTPException(status_code=400, detail=f"{field} 与签发的挑战不一致")

    number = envelope.get("number")
    if isinstance(number, bool) or not isinstance(number, int):
        raise HTTPException(status_code=400, detail="number 必须是整数")
    if not 0 <= number <= expected["maxnumber"]:
        raise HTTPException(status_code=400, detail=f"number 超出 0..{expected['maxnumber']} 范围")

    took = envelope.get("took")
    if isinstance(took, bool) or not isinstance(took, (int, float)) or took < 0:
        raise HTTPException(status_code=400, detail="took 必须是非负数字")

    digest = _sha256_hex(str(expected["salt"]) + str(number))
    if not digest.startswith(str(expected["challenge"])):
        raise HTTPException(status_code=400, detail="哈希不满足难度要求，number 不对")
    return {"ok": True}


# --------------------------------------------------------------------------- #
# Friendly（简化协议）
# --------------------------------------------------------------------------- #


class FriendlyVerifyRequest(BaseModel):
    token: str = Field(min_length=1, max_length=_MAX_TOKEN_CHARS)
    # base64("<puzzle>:<nonce>")，页面写进 input[name="frc-captcha-response"]。
    response: str = Field(min_length=1, max_length=_MAX_RESPONSE_CHARS)


def _leading_zero_bits(digest: bytes, bits: int) -> bool:
    """摘要的前 ``bits`` 个二进制位是否全为 0。"""
    full_bytes, rest_bits = divmod(bits, 8)
    if any(byte != 0 for byte in digest[:full_bytes]):
        return False
    if not rest_bits:
        return True
    return digest[full_bytes] >> (8 - rest_bits) == 0


@router.post("/friendly/challenge")
def friendly_challenge() -> dict[str, Any]:
    """签发一个 Friendly 形态的 puzzle；难度单位是二进制位。"""
    data = {"puzzle": secrets.token_hex(16), "difficulty": FRIENDLY_DIFFICULTY_BITS}
    token = _store("friendly", data)
    return {**data, "token": token}


@router.post("/friendly/verify")
def friendly_verify(body: FriendlyVerifyRequest) -> dict[str, bool]:
    """校验 token/puzzle 与 ``sha256(puzzle + ":" + nonce)`` 的前导零比特。"""
    expected = _take(body.token, "friendly")
    try:
        raw = base64.b64decode(body.response, validate=True).decode("utf-8")
    except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=400, detail="response 不是合法的 base64 文本") from exc

    puzzle, separator, nonce = raw.partition(":")
    if not separator or not puzzle or not nonce:
        raise HTTPException(status_code=400, detail='response 必须是 base64("<puzzle>:<nonce>")')
    if puzzle != expected["puzzle"]:
        raise HTTPException(status_code=400, detail="puzzle 与签发的挑战不一致")
    if not nonce.isdigit() or len(nonce) > _MAX_NONCE_DIGITS:
        raise HTTPException(status_code=400, detail="nonce 必须是十进制非负整数")

    digest = hashlib.sha256(f"{puzzle}:{nonce}".encode()).digest()
    if not _leading_zero_bits(digest, int(expected["difficulty"])):
        raise HTTPException(status_code=400, detail="哈希前导零比特不足，nonce 不对")
    return {"ok": True}


# --------------------------------------------------------------------------- #
# 静态页
# --------------------------------------------------------------------------- #


@router.get("", include_in_schema=False)
def demos_index() -> FileResponse:
    return _page("index.html")


@router.get("/altcha", include_in_schema=False)
def altcha_page() -> FileResponse:
    return _page("altcha.html")


@router.get("/friendly", include_in_schema=False)
def friendly_page() -> FileResponse:
    return _page("friendly.html")


# 下一批（GeeTest / 数美）在这里追加，不要改 token 存储的复用方式：
#
#   GET  /demos/geetest          -> _page("geetest.html")
#   GET  /demos/geetest/assets   -> 返回 1x1 PNG 或缺口图（FileResponse）
#   POST /demos/geetest/verify   -> _take(body.token, "geetest")
#   GET  /demos/shumei           -> _page("shumei.html")
#   GET  /demos/shumei/challenge -> _store("shumei", {...}) + 返回图片（base64/PNG）
#   POST /demos/shumei/verify    -> _take(body.token, "shumei")
#
# 复用方式：`_store(kind, data)` 发 token，`_take(token, kind)` 取回期望数据；
# 过期/未知/类型不符都会抛 404，校验失败用 HTTPException(400, detail=...)。
# 页面标记必须出现在静态 HTML 里，detect.py 才能命中（不会执行 JS）。
