"""ALTCHA 的本地计算：v1 legacy 求解 + v2 参数边界校验。

移植自 ``trawl/packages/tiers/src/solvers/altchaPow.ts``。两种协议的信任边界完全不同：

* **v1 legacy** 的挑战字段很少，唯一的重活是 ``for n in 0..maxnumber`` 地算
  ``sha256(salt + str(n))``，因此把循环整个丢进 :func:`run_pow` 的一次性子进程
  （``altchaPow.ts:41-60``）。本地求解只负责命中 ``n`` 本身，**不组装提交值**；
  源在 ``altchaPow.ts:48-57`` 返回的是 base64(JSON) 证明 envelope（含
  algorithm/challenge/salt/signature/number/took），要把它当表单字段提交时用
  :func:`build_altcha_proof` 组装。
* **v2** 的 ``parameters`` 由页面提供，``memoryCost``/``cost`` 直接决定 Argon2/SCRYPT
  要分配多少内存。本模块只做**分配前的边界校验**（``altchaPow.ts:62-92``），
  不在这里做任何派生；越界一律 ``False``，让调用方干净地放弃，而不是先分配 2**30
  字节再失败。

两个函数都不 import playwright，也不联网。

**接线约束：** :func:`solve_altcha_v1` 内部是同步阻塞的 :func:`run_pow`（最坏约
3 秒），async 层必须先用 ``loop.run_in_executor`` 卸载；当前活页面的 ALTCHA 路径
按源实现只触发 widget 的 ``verify()``，不调用本地求解，因此没有事件循环上的调用点。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import re
import time
from typing import Any

from src.core.logging import get_logger
from src.services.challenge.pow.runtime import PowError, run_pow

logger = get_logger("challenge.altcha")

# ``altchaPow.ts:41-42``：maxnumber 的合法区间是 [0, 1_000_000]，越界是**无效挑战**
# 而不是「钳到上限再算」——源实现在这里直接 return undefined。
MAX_ALTCHA_NUMBER = 1_000_000

# ``altchaPow.ts:35``：salt 长度上限。
MAX_SALT_CHARS = 4_096

# ``altchaPow.ts:30``：整个挑战 JSON 的长度上限。
MAX_CHALLENGE_CHARS = 8_192

# ``altchaPow.ts:25``：nonce/salt/challenge 的十六进制格式，2..256 个字符。
_HEX = re.compile(r"(?:[0-9a-fA-F]{2}){1,128}")

# ``altchaPow.ts:76``：算法白名单，大小写敏感（源正则没有 i 标志）。
_SHA_ALGORITHM = re.compile(r"(?:PBKDF2/)?SHA-(256|384|512)")

# ``altchaPow.ts:68-70``：keyPrefix 是十六进制串，且不超过 keyLength 的字节数。
_KEY_PREFIX = re.compile(r"[0-9a-fA-F]+")

# 64MiB：``altchaPow.ts:85`` 的 SCRYPT 内存上限。
_SCRYPT_MAX_MEMORY = 64 * 1024 * 1024


def solve_altcha_v1(
    salt: str,
    challenge: str,
    maxnumber: int,
    *,
    timeout_ms: int = 1_000,
) -> int | None:
    """在子进程里搜索 ``n`` 使 ``sha256(salt + str(n)) == challenge``。

    参数
    ----
    salt / challenge:
        v1 挑战里的同名十六进制/文本字段；``challenge`` 必须匹配
        ``(?:[a-f\\d]{2}){1,128}``（``altchaPow.ts:38``）。
    maxnumber:
        搜索上界，**含**上界；合法区间 ``[0, 1_000_000]``，越界直接返回 ``None``
        而不是钳制（``altchaPow.ts:41-42``）。
    timeout_ms:
        交给 :func:`run_pow` 的超时预算，仍受运行时 1000ms 硬上限约束。

    返回
    ----
    命中的 ``n``；超时、未命中或参数非法返回 ``None``。返回值里没有 ``maxnumber``；
    源 ``altchaPow.ts:48-57`` 的 base64 证明 envelope 由 :func:`build_altcha_proof`
    组装，本函数只负责其中的 ``number`` 字段。
    """
    if not isinstance(salt, str) or len(salt) > MAX_SALT_CHARS:
        return None
    if not isinstance(challenge, str) or not _HEX.fullmatch(challenge):
        return None
    if isinstance(maxnumber, bool) or not isinstance(maxnumber, int):
        return None
    if not 0 <= maxnumber <= MAX_ALTCHA_NUMBER:
        return None

    request = json.dumps(
        {"salt": salt, "challenge": challenge, "maxnumber": maxnumber},
        ensure_ascii=False,
    ).encode("utf-8")

    try:
        result = run_pow(_solve_altcha_v1_job, request, timeout_ms)
    except PowError as exc:
        # 超时是最常见的一种，调用方只需要「没解出来」。
        logger.debug("ALTCHA v1 求解放弃：%s", exc)
        return None

    if not result or not result.isdigit():
        return None
    return int(result)


def build_altcha_proof(
    *,
    algorithm: str,
    challenge: str,
    salt: str,
    signature: str,
    number: int,
    took_ms: int,
) -> str:
    """组装 ALTCHA v1 legacy 的提交值：``base64(JSON.stringify(envelope))``。

    对应 ``altchaPow.ts:48-57``：键与顺序固定为
    ``algorithm, challenge, salt, signature, number, took``；JSON 无空格、
    ``ensure_ascii=False``，base64 用标准字母表。``powCaptchaPlan.ts:107`` 就是
    把这个串直接写进 ALTCHA 的表单字段（通常是 ``input[name="altcha"]``）。
    :func:`solve_altcha_v1` 只算 ``number``，envelope 的其余字段必须由调用方
    从原挑战里原样带回，否则服务端签名校验会失败。

    ``took_ms`` 对应源的 ``took``（``performance.now() - start`` 的毫秒数）；这里
    按契约以整数写入。
    """
    payload = json.dumps(
        {
            "algorithm": algorithm,
            "challenge": challenge,
            "salt": salt,
            "signature": signature,
            "number": number,
            "took": took_ms,
        },
        ensure_ascii=False,
        # 与 JSON.stringify 一致：键值之间没有空格。
        separators=(",", ":"),
    )
    return base64.b64encode(payload.encode("utf-8")).decode("ascii")


def validate_altcha_v2(prefix: str) -> bool:
    """校验 ALTCHA v2 的 ``parameters`` 是否落在源实现允许的范围内。

    ``prefix`` 可以是下面任意一种形态，函数都会先剥掉可选的 ``v2:`` 前缀，再按
    JSON → base64(JSON) 的顺序解析（真实隐藏字段常见 base64）：

    * 完整挑战：``{"parameters": {...}, "signature": "..."}``；
    * 只有参数：``{"algorithm": "...", ...}``（调用方已拆好 envelope）；
    * 上述两者的 base64 文本。

    逐条照 ``altchaPow.ts:62-92`` 校验：``algorithm`` 白名单、``keyLength``、
    ``keyPrefix``、``cost``、``parallelism``、``expiresAt``，以及 SCRYPT/ARGON2ID
    各自的内存与迭代上限。任何必填字段缺失、类型不对或越界都返回 ``False``；
    ``parallelism``/``expiresAt`` 只有**键缺失**才算「未提供」（源的
    ``!== undefined``），显式 ``null`` 属于提供了但非法，同样拒绝。

    这里**不做**任何派生运算，因此 2**30 的 ``memoryCost`` 也会在分配前被拒。
    """
    envelope = _parse_v2_prefix(prefix)
    if envelope is None:
        return False

    parameters = envelope.get("parameters", envelope)
    if not isinstance(parameters, dict):
        return False

    nonce = parameters.get("nonce")
    salt = parameters.get("salt")
    key_length = parameters.get("keyLength")
    key_prefix = parameters.get("keyPrefix")
    cost = parameters.get("cost")
    parallelism = parameters.get("parallelism")
    expires_at = parameters.get("expiresAt")

    if not _is_hex(nonce) or not _is_hex(salt):
        return False
    if not _is_integer(key_length, 64):
        return False
    if not isinstance(key_prefix, str) or not _KEY_PREFIX.fullmatch(key_prefix):
        return False
    # keyLength 已经确认是正整数，可以直接参与乘法。
    if len(key_prefix) > key_length * 2:
        return False
    if not _is_integer(cost, 1_000_000):
        return False
    # 源用 ``p.parallelism !== undefined``（``altchaPow.ts:72-73``）区分「没提供」与
    # 「提供了但非法」：JSON 里的显式 ``null`` 属于后者，必须拒绝，不能当成缺省。
    if "parallelism" in parameters and not _is_integer(parallelism, 4):
        return False
    if "expiresAt" in parameters:
        # ``altchaPow.ts:73``：``!Number.isFinite`` 或已过期都拒绝。
        if isinstance(expires_at, bool) or not isinstance(expires_at, (int, float)):
            return False
        if not math.isfinite(expires_at) or expires_at <= time.time():
            return False

    algorithm = parameters.get("algorithm")
    if not isinstance(algorithm, str):
        return False
    sha = _SHA_ALGORITHM.fullmatch(algorithm)
    if sha is None and algorithm not in {"SCRYPT", "ARGON2ID"}:
        return False

    if sha is not None:
        # ``altchaPow.ts:78``：派生键不能长于摘要本身。
        if key_length > int(sha.group(1)) / 8:
            return False
        # ``altchaPow.ts:79``：PBKDF2 自带迭代成本，不受这个 10000 的限制。
        if not algorithm.startswith("PBKDF2/") and cost > 10_000:
            return False

    if algorithm == "SCRYPT":
        memory_cost = parameters.get("memoryCost")
        if not _is_integer(memory_cost, 32):
            return False
        # 已确认是整数，但 JSON 的 ``16.0`` 会解析成 float；按位与之前先转 int。
        if cost < 2 or int(cost) & (int(cost) - 1):
            return False
        if 256 * cost * memory_cost > _SCRYPT_MAX_MEMORY:
            return False

    if algorithm == "ARGON2ID":
        memory_cost = parameters.get("memoryCost")
        if not _is_integer(memory_cost, 32_768):
            return False
        if memory_cost < 8 * (parallelism or 1):
            return False
        if cost > 10:
            return False

    return True


def _solve_altcha_v1_job(payload: bytes) -> bytes:
    """子进程任务：命中返回十进制 ``n``，未命中返回空字节。

    必须是模块级函数：``spawn``/``forkserver`` 会按模块名重新导入它。
    """
    request = json.loads(payload.decode("utf-8"))
    salt = str(request["salt"]).encode("utf-8")
    challenge = str(request["challenge"])
    limit = int(request["maxnumber"])

    for number in range(limit + 1):
        # 与 ``altchaPow.ts:44-47`` 一致：先 ``${salt}${number}`` 再取 hexdigest，
        # 比较的是字符串而不是字节。
        if hashlib.sha256(salt + b"%d" % number).hexdigest() == challenge:
            return str(number).encode("ascii")
    return b""


def _parse_v2_prefix(prefix: str) -> dict[str, Any] | None:
    """把 ``prefix`` 解析成一个 JSON 对象；任何异常都翻成 ``None``。"""
    if not isinstance(prefix, str):
        return None
    text = prefix.strip()
    if text.startswith("v2:"):
        text = text[3:].strip()
    if not text or len(text) > MAX_CHALLENGE_CHARS * 2:
        return None

    document = _load_object(text)
    if document is not None:
        return document

    decoded = _decode_base64(text)
    if decoded is None:
        return None
    return _load_object(decoded)


def _load_object(text: str) -> dict[str, Any] | None:
    """按源实现的 8192 字符上限解析 JSON 对象。"""
    if len(text) > MAX_CHALLENGE_CHARS:
        return None
    try:
        value = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _decode_base64(text: str) -> str | None:
    """容忍缺失的 ``=`` 填充，并顺带试一次 urlsafe 变体。"""
    padded = text + "=" * (-len(text) % 4)
    for decoder in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            return decoder(padded).decode("utf-8")
        except (binascii.Error, ValueError, UnicodeDecodeError):
            continue
    return None


def _is_hex(value: Any) -> bool:
    return isinstance(value, str) and bool(_HEX.fullmatch(value))


def _is_integer(value: Any, maximum: int) -> bool:
    """对应源实现的 ``integer(value, max)``：整数且 ``0 < value <= max``。

    JSON 里的 ``2.0`` 在 JS 里就是整数（``Number.isInteger(2.0) === true``），
    所以浮点值只要没有小数部分也接受；布尔值显式排除（Python 里 ``True`` 是 int）。
    """
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return 0 < value <= maximum
    if isinstance(value, float):
        return value.is_integer() and 0 < value <= maximum
    return False


__all__ = [
    "MAX_ALTCHA_NUMBER",
    "MAX_CHALLENGE_CHARS",
    "MAX_SALT_CHARS",
    "build_altcha_proof",
    "solve_altcha_v1",
    "validate_altcha_v2",
]
