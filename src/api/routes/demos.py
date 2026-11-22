"""自建的真机验证 demo：静态页 + 最小后端。

公开 demo 站经常改版或失效（ALTCHA 官方 demo 已经没有 widget、CAP demo 后端
不通、GeeTest 只剩 adaptive demo），所以由服务自己发挑战、自己验签，让
``src/services/challenge/`` 的求解器能在本机或部署实例上完整复现。

与其它 ``/api/v1`` 路由不同，这条 router **不挂 token 依赖**：它和 ``/guide``
一样只是测试页，不读写任何 profile 数据。挑战状态只存在进程内存里，重启即丢。

四组 demo：ALTCHA / Friendly（协议型）、GeeTest 滑块 / 数美点选（图像型）。图像
由 Pillow 现场生成，选择器与成功判据一律照抄 ``src/services/challenge/solvers/``，
所以页面上跑通就等于对应的求解器能解。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import json
import math
import pathlib
import random
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, Response
from PIL import Image, ImageChops, ImageDraw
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
# GeeTest（v4 滑块形态）
# --------------------------------------------------------------------------- #
#
# 页面把下面这些数字写死在同一份 HTML 里，两侧必须保持一致：
#   背景 340×212、拼图块 60×60、块起点 x=10、轨道 320、手柄 40。
# 求解器算拖动距离用 ``(轨道宽-手柄宽)/(背景宽-块宽)``，这里
# ``(320-40)/(340-60) = 1``，所以"缺口位移"与"手柄位移"一一对应，页面让块
# 1:1 跟随手柄即可。

GEETEST_WIDTH = 340
GEETEST_HEIGHT = 212
GEETEST_PIECE_SIZE = 60
GEETEST_PIECE_START_X = 10
GEETEST_TRACK_WIDTH = 320
GEETEST_HANDLE_WIDTH = 40
GEETEST_TOLERANCE_PX = 5.0

# 缺口中心最暗、向两侧迅速回升到 0.8 倍：``find_geetest_notch`` 按列均值取最暗列，
# 只有中心明确更低，返回的坐标才等于缺口左侧；凹坑太浅会被噪点带偏。
_GEETEST_NOTCH_CENTER_GAIN = 0.5
_GEETEST_NOTCH_EDGE_GAIN = 0.8
_GEETEST_NOTCH_SIGMA_PX = 5.0


def _png_bytes(image: Image.Image) -> bytes:
    """把 PIL 图像编码成 PNG 字节（挑战状态里存的就是它）。"""
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _geetest_texture(rng: random.Random) -> Image.Image:
    """340×212 纹理：纵向随机渐变 + 每像素高斯噪点。

    渐变刻意只走纵向：``find_geetest_notch`` 按列取亮度均值，横向渐变会把"最暗
    列"从缺口中心系统性拉偏；噪点提供足够的纹理方差，让 NCC 有唯一峰。
    """
    strips: list[Image.Image] = []
    for _ in range(3):
        base = rng.randint(60, 140)
        span = rng.randint(30, 70)
        strip = Image.new("L", (1, GEETEST_HEIGHT))
        pixels = strip.load()
        for y in range(GEETEST_HEIGHT):
            value = round(base + span * y / (GEETEST_HEIGHT - 1))
            pixels[0, y] = min(255, max(0, value))
        strips.append(strip.resize((GEETEST_WIDTH, GEETEST_HEIGHT), Image.Resampling.NEAREST))
    gradient = Image.merge("RGB", strips)
    # effect_noise 是 C 实现（均值 128、给定标准差），比逐像素 Python 循环快两个量级。
    noise = Image.effect_noise((GEETEST_WIDTH, GEETEST_HEIGHT), 30).convert("RGB")
    return ImageChops.add(gradient, noise, scale=1.0, offset=-128)


def _darken_notch(image: Image.Image, left: int, top: int) -> None:
    """把缺口区域按列压暗：中心最深、边缘回升，模拟滑块题目的凹槽。"""
    pixels = image.load()
    center = left + GEETEST_PIECE_SIZE / 2
    for x in range(left, left + GEETEST_PIECE_SIZE):
        distance = (x + 0.5 - center) / _GEETEST_NOTCH_SIGMA_PX
        gain = _GEETEST_NOTCH_CENTER_GAIN + (
            _GEETEST_NOTCH_EDGE_GAIN - _GEETEST_NOTCH_CENTER_GAIN
        ) * (1.0 - math.exp(-distance * distance))
        for y in range(top, top + GEETEST_PIECE_SIZE):
            red, green, blue = pixels[x, y]
            pixels[x, y] = (round(red * gain), round(green * gain), round(blue * gain))


def _build_geetest(rng: random.Random) -> dict[str, Any]:
    """生成一张滑块题：背景（带压暗缺口）+ 从缺口处切下的拼图块（带 alpha）。

    拼图块取**未压暗**的原始纹理，所以 NCC 匹配的峰值就在缺口处；压暗只是给
    ``find_geetest_notch`` 的截图兜底提供"最暗列"。
    """
    texture = _geetest_texture(rng)
    notch_x = rng.randint(80, GEETEST_WIDTH - GEETEST_PIECE_SIZE - 40)
    notch_y = rng.randint(40, GEETEST_HEIGHT - GEETEST_PIECE_SIZE - 40)
    piece = texture.crop(
        (notch_x, notch_y, notch_x + GEETEST_PIECE_SIZE, notch_y + GEETEST_PIECE_SIZE)
    ).convert("RGBA")
    background = texture.copy()
    _darken_notch(background, notch_x, notch_y)
    return {
        "bg": _png_bytes(background),
        "piece": _png_bytes(piece),
        # 拼图块相对背景的纵向偏移（solver 的 ``top``），页面用它定位块。
        "top": notch_y,
        "notch_x": notch_x,
        # 期望的手柄位移：块从 x=10 出发，落到缺口左侧。
        "answer": float(notch_x - GEETEST_PIECE_START_X),
    }


class GeetestVerifyRequest(BaseModel):
    token: str = Field(min_length=1, max_length=_MAX_TOKEN_CHARS)
    # 页面松手时上报的拼图块位移（CSS px）。
    x: float


@router.post("/geetest/challenge")
def geetest_challenge() -> dict[str, Any]:
    """签发一道滑块题；图片走 ``/geetest/assets`` 按 token 取。"""
    data = _build_geetest(random.Random())
    token = _store("geetest", data)
    return {"token": token, "top": data["top"]}


@router.get("/geetest/assets", include_in_schema=False)
def geetest_assets(
    token: str = Query(min_length=1, max_length=_MAX_TOKEN_CHARS),
    kind: str = Query(min_length=1, max_length=16),
) -> Response:
    """返回挑战图：``kind=bg`` 是背景，``kind=piece`` 是带 alpha 的拼图块。"""
    data = _take(token, "geetest")
    if kind not in ("bg", "piece"):
        raise HTTPException(status_code=400, detail="kind 只能是 bg 或 piece")
    return Response(
        content=data[kind],
        media_type="image/png",
        headers={"Cache-Control": "no-store"},
    )


@router.post("/geetest/verify")
def geetest_verify(body: GeetestVerifyRequest) -> dict[str, bool]:
    """位移与签发时的缺口位置相差 ≤5px 才算通过。"""
    expected = _take(body.token, "geetest")
    if not math.isfinite(body.x):
        raise HTTPException(status_code=400, detail="x 必须是有限数值")
    if abs(body.x - float(expected["answer"])) > GEETEST_TOLERANCE_PX:
        raise HTTPException(
            status_code=400,
            detail=f"滑块位置偏差超过 {GEETEST_TOLERANCE_PX:g}px，请重试",
        )
    return {"ok": True}


# --------------------------------------------------------------------------- #
# 数美（mode-spatial_select 点选）
# --------------------------------------------------------------------------- #
#
# 提示语只允许命中一个颜色组、且必须含"最小"：这是
# ``shumei_image.analyze_click_captcha`` 的硬条件。四个中心色对应它的四个色相
# 窗口；橙归黄、紫归蓝，所以这里只用四个中心色，避免提示语撞上两组。

SHUMEI_WIDTH = 300
SHUMEI_HEIGHT = 150
SHUMEI_BACKGROUND = (150, 150, 150)
SHUMEI_COLORS: dict[str, tuple[int, int, int]] = {
    "红": (200, 40, 40),
    "黄": (235, 200, 45),
    "绿": (40, 170, 70),
    "蓝": (50, 80, 220),
}

# 3×2 的格子：每块色块在各自格子内抖动，天然不重叠，也不会被 5×5 闭运算粘连。
_SHUMEI_CELLS: tuple[tuple[int, int], ...] = tuple(
    (column * 100, row * 75) for row in range(2) for column in range(3)
)


def _build_shumei(rng: random.Random) -> dict[str, Any]:
    """生成 300×150 点选题：6 个实心椭圆，目标色里面积最小的那个是答案。

    目标色有两个块（小 18-22px、大 30-34px），其余颜色各一块 24-30px；所以目标
    色组的"最小块"唯一，且明显小于同组的大块。提示语写成"图中{颜色}色的最小
    色块"——只命中一个颜色组、且含"最小"。
    """
    target = rng.choice(list(SHUMEI_COLORS))
    others = [name for name in SHUMEI_COLORS if name != target]
    # 第三项标记"这是答案块"：计划会被打乱，不能靠"第一个目标色"来认。
    plan: list[tuple[str, int, bool]] = [
        (target, rng.randint(18, 22), True),
        (target, rng.randint(30, 34), False),
    ]
    plan.extend((name, rng.randint(24, 30), False) for name in others)
    plan.append((rng.choice(others), rng.randint(24, 30), False))
    rng.shuffle(plan)

    cells = list(_SHUMEI_CELLS)
    rng.shuffle(cells)
    image = Image.new("RGB", (SHUMEI_WIDTH, SHUMEI_HEIGHT), SHUMEI_BACKGROUND)
    draw = ImageDraw.Draw(image)
    target_box: tuple[int, int, int, int] | None = None
    for (name, side, is_target), (cell_x, cell_y) in zip(plan, cells, strict=True):
        left = cell_x + rng.randint(6, 100 - side - 6)
        top = cell_y + rng.randint(6, 75 - side - 6)
        box = (left, top, left + side, top + side)
        draw.ellipse(box, fill=SHUMEI_COLORS[name])
        if is_target:
            target_box = box
    if target_box is None:  # pragma: no cover - 计划里必有一个小目标块
        raise RuntimeError("数美 demo 没有生成目标色块")
    return {
        "png": _png_bytes(image),
        "prompt": f"请点击图中{target}色的最小色块",
        "target": target,
        "box": target_box,
    }


class ShumeiVerifyRequest(BaseModel):
    token: str = Field(min_length=1, max_length=_MAX_TOKEN_CHARS)
    # 页面按图像像素（CSS 尺寸 = 自然尺寸）上报的点击坐标。
    x: float
    y: float


@router.get("/shumei/challenge", include_in_schema=False)
def shumei_challenge() -> JSONResponse:
    """签发一道点选题；图片以 data URI 返回，页面直接写进 ``<img>``。"""
    data = _build_shumei(random.Random())
    token = _store("shumei", data)
    encoded = base64.b64encode(data["png"]).decode("ascii")
    payload = {
        "token": token,
        "prompt": data["prompt"],
        "image": f"data:image/png;base64,{encoded}",
        "width": SHUMEI_WIDTH,
        "height": SHUMEI_HEIGHT,
    }
    return JSONResponse(payload, headers={"Cache-Control": "no-store"})


@router.post("/shumei/verify")
def shumei_verify(body: ShumeiVerifyRequest) -> dict[str, bool]:
    """点击落在目标色块的 bbox 内才算通过。"""
    expected = _take(body.token, "shumei")
    if not (math.isfinite(body.x) and math.isfinite(body.y)):
        raise HTTPException(status_code=400, detail="坐标必须是有限数值")
    left, top, right, bottom = expected["box"]
    if left <= body.x <= right and top <= body.y <= bottom:
        return {"ok": True}
    raise HTTPException(status_code=400, detail="点击位置不在目标色块内，请重试")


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


@router.get("/geetest", include_in_schema=False)
def geetest_page() -> FileResponse:
    return _page("geetest.html")


@router.get("/shumei", include_in_schema=False)
def shumei_page() -> FileResponse:
    return _page("shumei.html")
