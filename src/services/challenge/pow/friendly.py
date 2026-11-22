"""Friendly Captcha v1 的本地求解：ctypes 调用可选的 ``libpow_friendly_captcha``。

为什么必须有原生库：每个子解都要反复试 nonce，找 BLAKE2b-256 前 4 字节（小端）
低于 difficulty 阈值的那个（``trawl/packages/tiers/src/solvers/friendlyCaptchaPow.ts:32-70``）。
``2 ** 26`` 只是 JS fallback ``solvePuzzle`` 的 ``maxIterations`` 兜底；原生侧
（``native/powsolve/src/lib.rs:187-206``）没有这个上界，而是把 u32 nonce 空间跑满，
靠外层 ``run_pow`` 的硬超时打断。纯 Python 单线程一秒只能算几万次，在 1000ms 硬
上限里毫无意义，因此这里照源实现的第二条路径
（``friendlyCaptchaPow.ts:117-151``）走 ctypes：

* 库导出 ``pow_friendly_captcha(const uint8_t *puzzle, size_t len, uint32_t threads,
  uint8_t *out) -> int32_t``（``trawl/native/powsolve/src/lib.rs:214-243``）；
* ``out`` 每条 **5 字节**：``[solution_index, nonce_le(4)]``，最多 ``nSolutions`` 条；
* 返回值必须等于 ``nSolutions``，且每条的下标必须与顺序一致，否则整批作废
  （``friendlyCaptchaPow.ts:136-142``）。

**返回布局**：本模块把 5 字节记录展开成协议要求的 **8 字节/条**
``[index, 0, 0, 0, nonce_le]``（``friendlyCaptchaPow.ts:138-143``、
``tests/fixtures/friendlyCaptcha.ts:22-24``），调用方 base64 之后直接就是响应里的
第三段，不需要再补零。

**降级**：库不存在、加载失败、结果条数不符、超时，一律返回 ``None``，不抛异常；
缺库只记一次 ``logger.debug``（按候选库签名去重），避免每个挑战刷一行日志。
库路径可用环境变量 ``FOXPROFILE_POW_LIB`` 覆盖（兼容计划里的
``FOXPROFILE_POWSOLVE_LIB`` 别名）。
"""

from __future__ import annotations

import ctypes
import ctypes.util
import json
import os
import sys
from typing import Any

from src.core.logging import get_logger
from src.services.challenge.pow.runtime import PowError, run_pow

logger = get_logger("challenge.friendly")

# ``friendlyCaptchaPow.ts:19``：puzzle 本体的长度区间。
MIN_PUZZLE_BYTES = 32
MAX_PUZZLE_BYTES = 64

# ``lib.rs:92``：原生侧把线程数钳到 [1, 64]，这里提前钳好，payload 更稳定。
MAX_THREADS = 64

# 覆盖库路径的环境变量：以任务契约的 FOXPROFILE_POW_LIB 为准，另一个名字是
# 实现计划里的旧写法，保留成别名可以让两处文档都生效。
_LIBRARY_ENV_KEYS = ("FOXPROFILE_POW_LIB", "FOXPROFILE_POWSOLVE_LIB")

# 各平台的候选文件名：先找带协议名的专用库，再找 trawl 打包出来的 powsolve。
_LIBRARY_NAMES = {
    "darwin": ("libpow_friendly_captcha.dylib", "libpowsolve.dylib"),
    "nt": ("pow_friendly_captcha.dll", "powsolve.dll"),
}.get(sys.platform, ("libpow_friendly_captcha.so", "libpowsolve.so"))

# 常见安装目录；空字符串表示当前工作目录（也便于测试/本地开发直接放一个 .so）。
_LIBRARY_DIRS = {
    "darwin": ("", "/opt/powsolve/", "/usr/local/lib/"),
    "nt": ("",),
}.get(sys.platform, ("", "/opt/powsolve/", "/usr/local/lib/"))

# ``find_library`` 用的短名（去掉 lib 前缀与扩展名）。
_LIBRARY_STEMS = ("pow_friendly_captcha", "powsolve")

# 解析结果缓存：键是「实际生效的覆盖路径」（没有覆盖时是空串）。spawn/forkserver
# 的子进程拿不到父进程运行期改过的环境变量，所以解析只在父进程做一次，再把绝对
# 路径塞进 payload。
_RESOLVED: dict[str, str | None] = {}

# 已经提示过的库签名，用来保证「缺库只记一次」。
_LOGGED_MISSING: set[str] = set()


def solve_friendly_v1(
    puzzle: bytes,
    threads: int = 1,
    *,
    timeout_ms: int = 1_000,
) -> bytes | None:
    """解一个 Friendly Captcha v1 puzzle（32..64 字节的原始 puzzle）。

    参数
    ----
    puzzle:
        base64 解码后的 puzzle 本体，**不含** ``signature.`` 前缀。这里会再校验
        长度与 ``puzzle[14]``（子解数量，``friendlyCaptchaPow.ts:19-24``）。
    threads:
        交给原生库的线程数，钳到 ``[1, 64]``。
    timeout_ms:
        交给 :func:`run_pow` 的超时预算，仍受运行时 1000ms 硬上限约束。

    返回
    ----
    成功时是 ``nSolutions * 8`` 字节，每条 ``[index, 0, 0, 0, nonce_le]``；
    缺库、超时、参数非法或原生结果不自洽时返回 ``None``。
    """
    if not isinstance(puzzle, (bytes, bytearray, memoryview)):
        return None
    data = bytes(puzzle)
    if not MIN_PUZZLE_BYTES <= len(data) <= MAX_PUZZLE_BYTES:
        return None
    # ``friendlyCaptchaPow.ts:24``：nSolutions 至少为 1；``lib.rs:203`` 同样拒绝 0。
    solution_count = data[14]
    if solution_count == 0:
        return None

    key = _library_key()
    library = _library_path()
    if library is None:
        _debug_once(key, "没有找到 libpow_friendly_captcha/libpowsolve，Friendly v1 降级")
        return None

    request = json.dumps(
        {
            "puzzle": data.hex(),
            "threads": _clamp_threads(threads),
            "lib": library,
        }
    ).encode("utf-8")

    try:
        result = run_pow(_solve_friendly_v1_job, request, timeout_ms)
    except PowError as exc:
        # 超时/子进程崩溃都只是「这次没解出来」。
        logger.debug("Friendly v1 求解放弃：%s", exc)
        return None

    message = _decode_message(result)
    if message is None:
        return None
    error = message.get("error")
    if error is not None:
        if error in {"load", "missing"}:
            _debug_once(key, f"原生库加载失败（{error}），Friendly v1 降级")
        return None

    encoded = message.get("solutions")
    if not isinstance(encoded, str):
        return None
    try:
        solutions = bytes.fromhex(encoded)
    except ValueError:
        return None
    if len(solutions) != solution_count * 8:
        return None
    return solutions


def _solve_friendly_v1_job(payload: bytes) -> bytes:
    """子进程任务：加载原生库 → 求解 → 展开成 8 字节/条。

    所有失败都编码成 ``{"error": "..."}``，父进程据此安静降级。这个函数必须是
    模块级函数，``spawn``/``forkserver`` 才能按模块名重新导入。
    """
    request = json.loads(payload.decode("utf-8"))
    puzzle = bytes.fromhex(str(request["puzzle"]))
    threads = _clamp_threads(request.get("threads", 1))
    library = request.get("lib")

    if not isinstance(library, str) or not library:
        return b'{"error": "missing"}'
    if not MIN_PUZZLE_BYTES <= len(puzzle) <= MAX_PUZZLE_BYTES or puzzle[14] == 0:
        return b'{"error": "puzzle"}'

    try:
        native = ctypes.CDLL(library)
        symbol = native.pow_friendly_captcha
    except (OSError, AttributeError):
        return b'{"error": "load"}'

    symbol.argtypes = (
        ctypes.POINTER(ctypes.c_uint8),
        ctypes.c_size_t,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint8),
    )
    symbol.restype = ctypes.c_int32

    solution_count = puzzle[14]
    out = (ctypes.c_uint8 * (solution_count * 5))()
    source = (ctypes.c_uint8 * len(puzzle)).from_buffer_copy(puzzle)
    try:
        count = int(symbol(source, len(puzzle), threads, out))
    except Exception:  # noqa: BLE001 - 原生调用出错也必须降级而不是抛出
        return b'{"error": "call"}'

    raw = bytes(out)
    if count != solution_count:
        return b'{"error": "count"}'

    solutions = bytearray(solution_count * 8)
    for index in range(count):
        offset = index * 5
        # ``friendlyCaptchaPow.ts:140``：下标顺序不对说明 out 缓冲被写坏。
        if raw[offset] != index:
            return b'{"error": "index"}'
        solutions[index * 8] = index
        # [index, 0, 0, 0, nonce_le]：121..123 保持 0，后 4 字节是原生返回的 nonce。
        solutions[index * 8 + 4 : index * 8 + 8] = raw[offset + 1 : offset + 5]

    return json.dumps({"solutions": solutions.hex()}).encode("utf-8")


def _clamp_threads(value: Any) -> int:
    try:
        threads = int(value)
    except (TypeError, ValueError):
        return 1
    return max(1, min(threads, MAX_THREADS))


def _library_key() -> str:
    """当前生效的覆盖路径；没有覆盖时返回空串（代表按平台默认候选搜索）。"""
    for name in _LIBRARY_ENV_KEYS:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


def _library_path() -> str | None:
    """解析并缓存原生库路径；显式覆盖指向不存在的文件时直接判缺库。"""
    key = _library_key()
    if key in _RESOLVED:
        return _RESOLVED[key]

    resolved = _resolve_library(key)
    _RESOLVED[key] = resolved
    return resolved


def _resolve_library(key: str) -> str | None:
    if not key:
        return _search_default_library()
    # 覆盖是权威的：用户指定了哪个库就只认它，不去猜别的候选。
    return key if os.path.isfile(key) else None


def _search_default_library() -> str | None:
    for directory in _LIBRARY_DIRS:
        for name in _LIBRARY_NAMES:
            candidate = f"{directory}{name}"
            if os.path.isfile(candidate):
                return candidate
    # 走动态加载器的搜索路径（LD_LIBRARY_PATH / DYLD_LIBRARY_PATH 等）。
    for stem in _LIBRARY_STEMS:
        found = ctypes.util.find_library(stem)
        if found:
            return found
    return None


def _decode_message(result: bytes) -> dict[str, Any] | None:
    if not result:
        return None
    try:
        message = json.loads(result.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return message if isinstance(message, dict) else None


def _debug_once(key: str, message: str) -> None:
    """同一个库签名只提示一次：缺库时每个挑战都刷日志没有意义。"""
    if key in _LOGGED_MISSING:
        return
    _LOGGED_MISSING.add(key)
    logger.debug("%s（%s）", message, key or "默认候选")


__all__ = ["MAX_PUZZLE_BYTES", "MAX_THREADS", "MIN_PUZZLE_BYTES", "solve_friendly_v1"]
