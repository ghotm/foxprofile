"""Anubis 挑战的静态识别与参数提取。

移植自 ``trawl/packages/tiers/src/utils/anubis.ts``（DOM 摘要器的静态分支）与
``utils/nativePow.ts:64-177``（从 ``#anubis_challenge`` 信封读取 PoW 参数）。

与源实现一致：Anubis 墙可能返回 HTTP 200，因此识别只看页面结构，不看状态码。
``#anubis_version`` 单独出现只是普通文档；只有 version + 真正的 bootstrap 脚本，
或完整的 challenge 信封，才构成墙。DENY 页（version + ``reject.webp``）同样算墙。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any, Literal

from src.services.challenge.html_dom import Doc, parse_html

# 静态识别前的快速排除；大小写敏感，与 anubis.ts:53 一致。
_ANUBIS_HINT = re.compile(r"anubis_(?:challenge|version)|/\.within\.website/x/cmd/anubis/")
_ANUBIS_BOOTSTRAP = re.compile(r"/\.within\.website/x/cmd/anubis/static/js/main\.mjs(?:[?#]|$)")
_ANUBIS_REJECT_IMAGE = re.compile(
    r"/\.within\.website/x/cmd/anubis/static/img/reject\.webp(?:[?#]|$)"
)

# 源实现里 ``active`` 排除的容器：这些容器内的脚本不参与执行。
_INERT_TAGS = frozenset({"template", "noscript", "textarea", "style"})

# nativePow.ts 的 text() 上限：超长字段视为不可信。
_MAX_FIELD_LENGTH = 4096


def _attr(element, name: str) -> str | None:
    value = element.get(name)
    return value if isinstance(value, str) else None


def _text(element) -> str:
    return "".join(element.itertext())


def _is_active(element) -> bool:
    """元素自身及祖先都不在 template/noscript/textarea/style 内。"""
    node = element
    while node is not None:
        tag = node.tag
        if isinstance(tag, str) and tag.lower() in _INERT_TAGS:
            return False
        node = node.getparent()
    return True


def _page_state(html: str | None) -> Literal["challenge", "blocked"] | None:
    """按 ``inspectAnubisDocument`` 的静态规则返回墙的状态。"""
    html = html or ""
    if not _ANUBIS_HINT.search(html):
        return None
    doc = parse_html(html)
    version = False
    challenge = False
    bootstrap = False
    for script in doc.select("script"):
        if not _is_active(script):
            continue
        if _ANUBIS_BOOTSTRAP.search(_attr(script, "src") or ""):
            bootstrap = True
        script_id = _attr(script, "id")
        if script_id not in ("anubis_challenge", "anubis_version"):
            continue
        if (_attr(script, "type") or "").lower() != "application/json":
            continue
        try:
            data = json.loads(_text(script))
        except (TypeError, ValueError):
            # 无效元数据仍算墙——只要真正的 bootstrap 脚本在场。
            continue
        if script_id == "anubis_version":
            version = isinstance(data, str) and len(data) > 0
        else:
            challenge = _has_challenge_payload(data)
    rejected = version and any(
        _is_active(image) and _ANUBIS_REJECT_IMAGE.search(_attr(image, "src") or "")
        for image in doc.select("img")
    )
    if rejected:
        return "blocked"
    if challenge or (version and bootstrap):
        return "challenge"
    return None


def _has_challenge_payload(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    rules = data.get("rules")
    challenge = data.get("challenge")
    if not isinstance(rules, dict) or not isinstance(challenge, dict):
        return False
    return (
        bool(rules.get("algorithm"))
        and bool(challenge.get("id"))
        and bool(challenge.get("randomData"))
    )


def is_anubis_page(html: str) -> bool:
    """页面是否是 Anubis 挑战页（含 DENY 页）。

    与 ``hasAnubisChallenge`` 一致：``challenge`` 与 ``blocked`` 都算。
    """
    return _page_state(html) is not None


def anubis_page_state(html: str) -> Literal["challenge", "blocked"] | None:
    """页面的 Anubis 状态：``challenge``、``blocked``（DENY 页）或 ``None``。

    等待器用它把 DENY 页当成终态，而不是继续等到预算耗尽。
    """
    return _page_state(html)


def _json_script(doc: Doc, script_id: str) -> Any:
    """读取 ``<script id=... type="application/json">`` 的 JSON 值。

    语义照 ``nativePow.ts:64-72``：只认第一个同 id 元素；标签必须是 script，
    type 必须逐字为 ``application/json``（不去空白、不忽略大小写）。
    """
    for script in doc.select("script"):
        if _attr(script, "id") != script_id:
            continue
        if (_attr(script, "type") or "") != "application/json":
            return None
        try:
            return json.loads(_text(script))
        except (TypeError, ValueError):
            return None
    return None


def _trusted_text(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value) <= _MAX_FIELD_LENGTH


def anubis_challenge_params(html: str) -> dict | None:
    """从 ``#anubis_challenge`` 信封提取 PoW 参数；信封无效时返回 ``None``。

    返回的键（snake_case，供后续 PoW 模块直接使用）::

        challenge_id  挑战 id（字符串）
        random_data   参与哈希的随机数据（字符串）
        algorithm     fast / slow / sha256 / argon2id / hashx / preact / metarefresh
        difficulty    整数难度；缺失或类型不符时为 None
        base_prefix   ``#anubis_base_prefix`` 的字符串值，缺失时为空串
        public_url    ``#anubis_public_url`` 的字符串值，缺失或类型不符时为 None

    ``challenge_id`` / ``random_data`` / ``algorithm`` 任一无效都返回 ``None``，
    与 nativePow 的 ``planAnubis`` 拒绝条件一致。
    """
    doc = parse_html(html or "")
    data = _json_script(doc, "anubis_challenge")
    if not isinstance(data, dict):
        return None
    rules = data.get("rules")
    challenge = data.get("challenge")
    if not isinstance(rules, dict) or not isinstance(challenge, dict):
        return None
    challenge_id = challenge.get("id")
    random_data = challenge.get("randomData")
    algorithm = rules.get("algorithm")
    if not (_trusted_text(challenge_id) and _trusted_text(random_data)):
        return None
    if not _trusted_text(algorithm):
        return None
    difficulty = rules.get("difficulty")
    if not isinstance(difficulty, int) or isinstance(difficulty, bool):
        difficulty = None
    base_prefix = _json_script(doc, "anubis_base_prefix")
    public_url = _json_script(doc, "anubis_public_url")
    return {
        "challenge_id": challenge_id,
        "random_data": random_data,
        "algorithm": algorithm,
        "difficulty": difficulty,
        "base_prefix": base_prefix if isinstance(base_prefix, str) else "",
        "public_url": public_url if isinstance(public_url, str) else None,
    }


def anubis_digest_input(params: Mapping[str, Any]) -> str:
    """Anubis PoW 的 SHA-256 输入：``randomData`` 后直接拼 ``nonce`` 的十进制文本。

    对应 Anubis ``web/js/main.mjs`` 的 ``challenge + nonce`` 与
    ``nativePow.test.ts:63-65`` 的 ``sha256(`deadbeef${nonce}`)`` 向量。nonce 是
    非负整数时与 JS ``String(nonce)`` 逐字符一致；字符串 nonce 原样拼接。
    """
    random_data = params.get("random_data")
    if not isinstance(random_data, str):
        random_data = ""
    nonce = params.get("nonce", 0)
    if nonce is None:
        nonce = 0
    nonce_text = nonce if isinstance(nonce, str) else str(nonce)
    return f"{random_data}{nonce_text}"
