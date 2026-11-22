"""Friendly Captcha v1 本地求解：ctypes 调用原生库，缺库时安静降级。

金标来源：

* ``trawl/packages/tiers/tests/fixtures/friendlyCaptcha.ts:4-10`` —— puzzle 生成（32 字节，
  ``[12]=1``、``[14]=count``、``[15]=difficulty``，前缀 ``server-signature.``）；
* ``trawl/packages/tiers/tests/fixtures/friendlyCaptcha.ts:12-27`` —— 独立验算实现
  （128 字节填充、BLAKE2b-256、hash 前 4 字节按小端读、``< threshold``）；
* ``trawl/packages/tiers/tests/friendlyCaptchaPow.test.ts:5-14`` —— difficulty 0/1 的正解；
* ``trawl/packages/tiers/tests/friendlyCaptchaPow.test.ts:16-21`` —— 畸形输入全拒；
* ``trawl/packages/tiers/tests/friendlyCaptchaPow.test.ts:23-28`` —— 不可行解必须被
  硬超时打断，且不得回退到同步搜索；
* ``trawl/packages/tiers/src/solvers/friendlyCaptchaPow.ts:32-70`` —— 搜索算法；
  ``:117-151`` —— 原生库 ``pow_friendly_captcha``（out 每条 5 字节）；
* ``trawl/native/powsolve/src/lib.rs:214-243`` —— 原生 ABI：``(puzzle, len, threads, out) -> i32``。

本机默认没有 ``libpow_friendly_captcha``/``libpowsolve``，所以真正求解的用例会被
``skipif`` 跳过；缺库降级路径无条件执行。
"""

from __future__ import annotations

import base64
import hashlib
import logging
import math
import time

import pytest

from src.services.challenge.pow import friendly
from src.services.challenge.pow.friendly import solve_friendly_v1

_SIGNATURE = "server-signature"
_GOLD_DIFFICULTIES = [0, 1]


def _puzzle(difficulty: int = 1, count: int = 2) -> bytes:
    """``fixtures/friendlyCaptcha.ts:4-10`` 的逐字节复刻（不含 ``signature.`` 前缀）。"""
    puzzle = bytearray(32)
    puzzle[12] = 1
    puzzle[14] = count
    puzzle[15] = difficulty
    return bytes(puzzle)


def _fixture_input(difficulty: int = 1, count: int = 2) -> str:
    """``fixtures/friendlyCaptcha.ts:9``：``server-signature.<puzzle base64>``。"""
    return f"{_SIGNATURE}.{base64.b64encode(_puzzle(difficulty, count)).decode()}"


def _verify(puzzle: bytes, solutions: bytes) -> bool:
    """``fixtures/friendlyCaptcha.ts:12-27`` 的验算，逐位复刻。

    ``solutions`` 是协议要求的 8 字节/条布局 ``[index,0,0,0,nonce_le]``。
    """
    n_solutions = puzzle[14]
    if len(solutions) != n_solutions * 8:
        return False
    threshold = math.floor(2 ** ((255.999 - puzzle[15]) / 8))
    for index in range(n_solutions):
        record = solutions[index * 8 : (index + 1) * 8]
        if int.from_bytes(record[:4], "little") != index:
            return False
        padded = bytearray(128)
        padded[: len(puzzle)] = puzzle
        padded[120:128] = record
        digest = hashlib.blake2b(bytes(padded), digest_size=32).digest()
        if int.from_bytes(digest[:4], "little") >= threshold:
            return False
    return True


# 参考实现的固定向量：由 ``lib.rs:187-206`` 的 threads=1 语义（nonce 从 0 起按
# 1 递增）一次性生成，算法与 ``_verify`` 相同：对每个 index 找第一个
# ``blake2b-256(padded)[:4]``（小端）< threshold 的 nonce。
# puzzle 为 difficulty=128、nSolutions=2 的 32 字节布局；threshold=65530。
REFERENCE_PUZZLE_HEX = "0000000000000000000000000100028000000000000000000000000000000000"
REFERENCE_SOLUTIONS_HEX = "00000000f442000001000000ba080200"


def _library_available() -> bool:
    return friendly._library_path() is not None


requires_library = pytest.mark.skipif(
    not _library_available(),
    reason="本机没有 libpow_friendly_captcha/libpowsolve，原生求解用例不可执行",
)


@pytest.fixture
def missing_library(monkeypatch, tmp_path):
    """把覆盖路径指到一个不存在的文件：确定性地走「缺库」分支。"""
    path = tmp_path / "missing" / "libpow_friendly_captcha.so"
    monkeypatch.setenv("FOXPROFILE_POW_LIB", str(path))
    monkeypatch.setattr(friendly, "_RESOLVED", {})
    monkeypatch.setattr(friendly, "_LOGGED_MISSING", set())
    return path


# --------------------------------------------------------------------------- #
# 缺库降级：本机默认路径
# --------------------------------------------------------------------------- #


def test_missing_library_returns_none_without_raising(missing_library):
    started = time.monotonic()
    assert solve_friendly_v1(_puzzle(1)) is None
    assert time.monotonic() - started < 0.5


def test_missing_library_is_logged_only_once(missing_library, caplog):
    caplog.set_level(logging.DEBUG, logger="foxprofile.challenge.friendly")

    assert solve_friendly_v1(_puzzle(1)) is None
    assert solve_friendly_v1(_puzzle(0)) is None

    records = [r for r in caplog.records if r.name == "foxprofile.challenge.friendly"]
    assert len(records) == 1, [r.getMessage() for r in records]
    assert records[0].levelno == logging.DEBUG


def test_infeasible_puzzle_does_not_fall_back_to_a_synchronous_search(missing_library):
    """``friendlyCaptchaPow.test.ts:23-27``：2**26 次/子解不可能跑完，必须立刻放弃。"""
    started = time.monotonic()
    # difficulty 255 → threshold = floor(2**(0.999/8)) = 1，几乎不可能命中。
    assert solve_friendly_v1(_puzzle(255, 255)) is None
    assert time.monotonic() - started < 0.5


# --------------------------------------------------------------------------- #
# 参数边界：根本不进入子进程
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "puzzle",
    [
        b"",
        b"x" * 16,
        b"x" * 31,
        b"x" * 65,
        b"x" * 128,
        _puzzle(1, count=0),  # ``friendlyCaptchaPow.ts:24``：nSolutions 不得为 0
    ],
    ids=["empty", "16b", "31b", "65b", "128b", "zero-solutions"],
)
def test_invalid_puzzles_are_rejected_before_the_library_is_loaded(puzzle, missing_library, caplog):
    caplog.set_level(logging.DEBUG, logger="foxprofile.challenge.friendly")
    started = time.monotonic()

    assert solve_friendly_v1(puzzle) is None

    # 连「缺库」日志都不该出现：参数校验在加载之前就结束了。
    assert not [r for r in caplog.records if r.name.startswith("foxprofile.challenge")]
    assert time.monotonic() - started < 0.1


def test_non_bytes_puzzle_is_rejected(missing_library):
    assert solve_friendly_v1("not-bytes") is None  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# 协议验算：不依赖原生库，默认 CI 也一定会跑
# --------------------------------------------------------------------------- #


def test_reference_solutions_verify_without_the_native_library():
    """把参考实现生成的固定解直接喂给 ``_verify``；这条用例永不 skip。"""
    puzzle = bytes.fromhex(REFERENCE_PUZZLE_HEX)
    solutions = bytes.fromhex(REFERENCE_SOLUTIONS_HEX)

    assert puzzle[14] == 2 and puzzle[15] == 128
    assert len(solutions) == puzzle[14] * 8
    assert _verify(puzzle, solutions) is True


def test_corrupting_a_solution_index_fails_verification():
    """把第二条记录的 index 从 1 改成 7：哈希仍可能过，但下标绑定必须失败。"""
    puzzle = bytes.fromhex(REFERENCE_PUZZLE_HEX)
    solutions = bytearray(bytes.fromhex(REFERENCE_SOLUTIONS_HEX))
    assert solutions[8] == 1
    solutions[8] = 7

    assert _verify(puzzle, bytes(solutions)) is False


# --------------------------------------------------------------------------- #
# 有库时：跑 trawl 的金标向量
# --------------------------------------------------------------------------- #


@requires_library
@pytest.mark.parametrize("difficulty", _GOLD_DIFFICULTIES)
def test_solves_every_sub_puzzle_of_the_upstream_gold_vectors(difficulty):
    """``friendlyCaptchaPow.test.ts:5-14``：difficulty 0/1，count=2。"""
    puzzle = _puzzle(difficulty)

    solutions = solve_friendly_v1(puzzle)

    assert solutions is not None
    assert len(solutions) == puzzle[14] * 8
    assert _verify(puzzle, solutions)


@requires_library
def test_proofs_are_bound_to_the_puzzle_they_solved():
    """``friendlyCaptchaPow.test.ts:12``：换一个 puzzle 的 proof 不能互认。

    这里用条目数不同的 puzzle（3 个子解 vs 2 个子解）做确定性对照；源测试用
    ``friendlyPuzzle(2)`` 时先失配的是 ``signature.puzzle`` 前缀，而不是哈希。
    """
    solved = solve_friendly_v1(_puzzle(1))
    assert solved is not None
    assert not _verify(_puzzle(1, count=3), solved)


@requires_library
def test_infeasible_puzzle_times_out_with_the_library():
    """``friendlyCaptchaPow.test.ts:23-27``：有库时也要按 30ms 预算放弃。"""
    started = time.monotonic()
    assert solve_friendly_v1(_puzzle(255, 255), timeout_ms=30) is None
    assert time.monotonic() - started < 1.5


def test_base64_puzzles_from_the_fixture_decode_to_the_expected_layout():
    """守住金标本体：``fixtures/friendlyCaptcha.ts:9`` 的 ``signature.base64`` 布局。"""
    for difficulty in _GOLD_DIFFICULTIES:
        signature, _, encoded = _fixture_input(difficulty).partition(".")
        assert signature == _SIGNATURE
        decoded = base64.b64decode(encoded)
        assert decoded[14] == 2
        assert decoded[15] == difficulty
