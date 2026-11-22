"""ALTCHA 本地求解：v1 legacy 暴力搜索与 v2 参数边界校验。

金标与边界全部搬自 trawl；测试注释里的行号指向下列源文件：

* ``trawl/packages/tiers/src/solvers/altchaPow.ts:41-60`` —— v1 搜索与 ``maxnumber`` 上限；
* ``trawl/packages/tiers/src/solvers/altchaPow.ts:62-92`` —— v2 ``parameters`` 的逐条校验；
* ``trawl/packages/tiers/tests/altchaPow.test.ts:7-20`` —— legacy 金标（salt/maxnumber/number）；
* ``trawl/packages/tiers/tests/altchaPow.test.ts:22-80`` —— prefix 八算法金标参数；
* ``trawl/packages/tiers/tests/altchaPow.test.ts:82-111`` —— 畸形与超限参数全拒；
* ``trawl/packages/tiers/tests/altchaPow.test.ts:113-137`` —— 昂贵任务按超时中断。
"""

from __future__ import annotations

import base64
import json
import time

import pytest

from src.services.challenge.pow.altcha import (
    build_altcha_proof,
    solve_altcha_v1,
    validate_altcha_v2,
)

# ``altchaPow.test.ts:8-13``：SHA-256 金标。
# challenge = sha256("server-salt" + "3")，源在测试里现算；这里写死以便离线复算。
GOLD_SALT = "server-salt"
GOLD_CHALLENGE = "1b2a610100393848a4147363776f298daebe72ccf11c7d03a8d3bced21f56327"
GOLD_MAXNUMBER = 3
GOLD_NUMBER = 3
GOLD_SIGNATURE = "server-signature"

# ``altchaPow.test.ts:130-135``：源用例省略 ``maxnumber``（默认 1_000_000）后命中
# number 0；Python 的 ``solve_altcha_v1`` 没有默认值，因此这里显式传 0——搜索在 0
# 处就命中，与源用例的判定等价，也不会真的跑满一百万次。
FAST_SALT = "fast"
FAST_CHALLENGE = "2310f0403e0e8ec0c7cc35689b12262ff729b19a088a90841ee6c7ac840d1a2a"

# ``altchaPow.test.ts:113-119``：永远命不中的挑战。
IMPOSSIBLE_CHALLENGE = "ff" * 64


def _envelope(parameters: dict[str, object]) -> str:
    """把 parameters 包成 v2 的完整挑战 JSON（``altchaPow.test.ts:62-74`` 的结构）。"""
    return json.dumps({"parameters": parameters, "signature": "server-signature"})


# ``altchaPow.test.ts:22-73``：八个算法共用同一组 nonce/salt/keyLength，只有
# cost/memoryCost 与算法名不同（SCRYPT 用 cost=16、memoryCost=1）。
# keyPrefix 在源里是现算出来的派生键；这里只校验「hex 且不超过 keyLength*2」
# （``altchaPow.ts:69-70``），因此用等长的 hex 串代替，不影响边界判定。
_GOLD_PREFIX_PARAMETERS = [
    ("SHA-256", 2, 32),
    ("SHA-384", 2, 32),
    ("SHA-512", 2, 32),
    ("PBKDF2/SHA-256", 2, 32),
    ("PBKDF2/SHA-384", 2, 32),
    ("PBKDF2/SHA-512", 2, 32),
    ("SCRYPT", 16, 1),
    ("ARGON2ID", 2, 32),
]


def _gold_parameters(algorithm: str, cost: int, memory_cost: int) -> dict[str, object]:
    return {
        "algorithm": algorithm,
        "nonce": "1112131415161718191a1b1c1d1e1f20",
        "salt": "0102030405060708090a0b0c0d0e0f10",
        "cost": cost,
        "keyLength": 32,
        "keyPrefix": "00" * 32,
        "memoryCost": memory_cost,
        "parallelism": 1,
    }


# --------------------------------------------------------------------------- #
# v1：在子进程里搜索 H(salt + str(n)) == challenge
# --------------------------------------------------------------------------- #


def test_solves_the_upstream_legacy_gold_vector():
    """``altchaPow.test.ts:7-20``：salt/maxnumber/number 三项逐字照搬。"""
    number = solve_altcha_v1(GOLD_SALT, GOLD_CHALLENGE, GOLD_MAXNUMBER)

    assert number == GOLD_NUMBER
    assert isinstance(number, int)
    # 本地求解只负责 number；源在 :48-57 组装 base64 证明 envelope，
    # 对应本模块的 build_altcha_proof（见下面的往返用例）。
    assert not isinstance(number, tuple)


# ``altchaPow.ts:48-57``：源返回
# base64(JSON.stringify({algorithm, challenge, salt, signature, number, took}))。
# 这里直接钉死序列化结果：键顺序、无空格、ensure_ascii=False 都与源一致。
GOLD_PROOF_JSON = (
    '{"algorithm":"SHA-256",'
    f'"challenge":"{GOLD_CHALLENGE}",'
    f'"salt":"{GOLD_SALT}",'
    f'"signature":"{GOLD_SIGNATURE}",'
    f'"number":{GOLD_NUMBER},'
    '"took":12}'
)


def test_build_altcha_proof_matches_the_upstream_envelope():
    proof = build_altcha_proof(
        algorithm="SHA-256",
        challenge=GOLD_CHALLENGE,
        salt=GOLD_SALT,
        signature=GOLD_SIGNATURE,
        number=GOLD_NUMBER,
        took_ms=12,
    )

    raw = base64.b64decode(proof)
    assert raw.decode("utf-8") == GOLD_PROOF_JSON
    # 标准字母表：重新编码必须逐字相同（urlsafe 会把 +/ 换成 -_）。
    assert base64.b64encode(raw).decode("ascii") == proof

    decoded = json.loads(raw)
    assert list(decoded) == ["algorithm", "challenge", "salt", "signature", "number", "took"]
    assert decoded == {
        "algorithm": "SHA-256",
        "challenge": GOLD_CHALLENGE,
        "salt": GOLD_SALT,
        "signature": GOLD_SIGNATURE,
        "number": GOLD_NUMBER,
        "took": 12,
    }


def test_build_altcha_proof_keeps_non_ascii_text_unscaped():
    """``ensure_ascii=False``：salt/signature 里的非 ASCII 字符原样进 JSON。"""
    proof = build_altcha_proof(
        algorithm="SHA-256",
        challenge=GOLD_CHALLENGE,
        salt="服务器盐",
        signature="签名",
        number=0,
        took_ms=1,
    )

    raw = base64.b64decode(proof).decode("utf-8")
    assert "服务器盐" in raw and "签名" in raw
    assert "\\u" not in raw


def test_solved_number_round_trips_through_the_proof_envelope():
    """端到端：本地求解出 n → 组装 envelope → 解出的 number 仍是 n。"""
    number = solve_altcha_v1(GOLD_SALT, GOLD_CHALLENGE, GOLD_MAXNUMBER)
    assert number == GOLD_NUMBER

    proof = build_altcha_proof(
        algorithm="SHA-256",
        challenge=GOLD_CHALLENGE,
        salt=GOLD_SALT,
        signature=GOLD_SIGNATURE,
        number=number,
        took_ms=42,
    )
    assert json.loads(base64.b64decode(proof))["number"] == number


def test_solves_the_zero_iteration_vector():
    """``altchaPow.test.ts:130-135``：number=0 也要能命中。"""
    assert solve_altcha_v1(FAST_SALT, FAST_CHALLENGE, 0) == 0


def test_miss_returns_none():
    assert solve_altcha_v1(FAST_SALT, IMPOSSIBLE_CHALLENGE, 50) is None


def test_timeout_returns_none_and_stays_within_the_hard_cap():
    """``altchaPow.test.ts:113-129``：昂贵搜索必须被硬超时打断，而不是跑完。"""
    started = time.monotonic()
    result = solve_altcha_v1("slow", IMPOSSIBLE_CHALLENGE, 1_000_000, timeout_ms=50)
    elapsed = time.monotonic() - started

    assert result is None
    assert elapsed < 1.5, f"超时没有生效：{elapsed:.2f}s"


def test_maxnumber_above_the_source_limit_is_rejected_without_searching():
    """``altchaPow.ts:41-42``：maxnumber > 1_000_000 直接判无效，不做钳制。

    用一个「一定会命中 0」的挑战来证明它没有退化成搜索：若被钳到 1_000_000，
    这里会先命中 0 而不是返回 None。
    """
    started = time.monotonic()
    assert solve_altcha_v1(FAST_SALT, FAST_CHALLENGE, 1_000_001) is None
    assert time.monotonic() - started < 0.3


@pytest.mark.parametrize("maxnumber", [-1, -1_000_000])
def test_negative_maxnumber_is_rejected(maxnumber):
    assert solve_altcha_v1(FAST_SALT, FAST_CHALLENGE, maxnumber) is None


def test_non_hex_challenge_is_rejected_like_the_source():
    """``altchaPow.ts:38``：challenge 必须匹配 ``(?:[a-f\\d]{2}){1,128}``。"""
    assert solve_altcha_v1(FAST_SALT, "not-a-digest", 10) is None
    assert solve_altcha_v1(FAST_SALT, "abc", 10) is None  # 奇数长度


# --------------------------------------------------------------------------- #
# v2：只校验参数上限，不做任何派生
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(("algorithm", "cost", "memory_cost"), _GOLD_PREFIX_PARAMETERS)
def test_accepts_every_upstream_prefix_algorithm(algorithm, cost, memory_cost):
    """``altchaPow.test.ts:22-80``：八个算法在合法参数下都必须通过。"""
    assert validate_altcha_v2(_envelope(_gold_parameters(algorithm, cost, memory_cost)))


def test_accepts_the_envelope_after_base64_and_v2_prefix():
    """隐藏字段实际拿到的可能是 base64；``v2:`` 前缀也要能剥掉。"""
    encoded = base64.b64encode(_envelope(_gold_parameters("SHA-256", 2, 32)).encode()).decode()

    assert validate_altcha_v2(encoded)
    assert validate_altcha_v2(f"v2:{encoded}")


def test_accepts_a_bare_parameters_object():
    """有的调用方已经拆好 parameters，不需要外层 envelope。"""
    assert validate_altcha_v2(json.dumps(_gold_parameters("SHA-256", 2, 32)))


def test_accepts_future_expires_at_and_rejects_expired():
    """``altchaPow.ts:73``：``expiresAt * 1000`` 必须严格大于当前时间。"""
    now = int(time.time())
    future = _gold_parameters("SHA-256", 2, 32)
    future["expiresAt"] = now + 60
    expired = _gold_parameters("SHA-256", 2, 32)
    expired["expiresAt"] = now - 1

    assert validate_altcha_v2(_envelope(future))
    assert not validate_altcha_v2(_envelope(expired))


def _with(**overrides: object) -> str:
    parameters = _gold_parameters("SHA-256", 2, 32)
    parameters.update(overrides)
    return _envelope(parameters)


REJECTED_PREFIXES = {
    # ``altchaPow.test.ts:83-111``：源里的三个畸形用例。
    "arg memoryCost 2**30": _envelope(
        {
            "algorithm": "ARGON2ID",
            "nonce": "11",
            "salt": "22",
            "keyPrefix": "00",
            "keyLength": 32,
            "cost": 1,
            "memoryCost": 2**30,
        }
    ),
    "scrypt cost 2**30": _envelope(
        {
            "algorithm": "SCRYPT",
            "nonce": "11",
            "salt": "22",
            "keyPrefix": "00",
            "keyLength": 32,
            "cost": 2**30,
            "memoryCost": 8,
        }
    ),
    # ``altchaPow.ts:76-77``：算法白名单。
    "unknown algorithm": _with(algorithm="MD5"),
    "lowercase sha256": _with(algorithm="sha256"),
    # ``altchaPow.ts:65-70``：hex 与 keyLength/keyPrefix。
    "odd hex nonce": _with(nonce="1"),
    "non-hex salt": _with(salt="zz"),
    "keyLength zero": _with(keyLength=0),
    "keyLength above 64": _with(keyLength=65),
    "keyPrefix not hex": _with(keyPrefix="xyz"),
    "keyPrefix too long": _with(keyPrefix="00" * 33),
    # ``altchaPow.ts:71-72``：cost / parallelism。
    "cost zero": _with(cost=0),
    "cost above one million": _with(cost=1_000_001),
    "parallelism above four": _with(parallelism=5),
    # ``altchaPow.ts:73``：expiresAt 必须是有限数（布尔在 Python 里是 int，要排除）。
    "expiresAt not finite": _with(expiresAt=float("nan")),
    "expiresAt is a boolean": _with(expiresAt=True),
    # ``altchaPow.ts:78-79``：SHA 的 keyLength 与迭代上限。
    "sha256 keyLength 33": _with(keyLength=33),
    "sha256 cost above 10000": _with(cost=10_001),
    # ``altchaPow.ts:80-87``：SCRYPT 的 memoryCost、2 的幂与 64MiB 上限。
    "scrypt cost not a power of two": _with(algorithm="SCRYPT", cost=3, memoryCost=1),
    "scrypt memoryCost above 32": _with(algorithm="SCRYPT", cost=16, memoryCost=33),
    "scrypt above 64MiB": _with(algorithm="SCRYPT", cost=65_536, memoryCost=32),
    # ``altchaPow.ts:88-92``：ARGON2ID 的 cost 与 memoryCost 下限。
    "argon cost above ten": _with(algorithm="ARGON2ID", cost=11, memoryCost=32),
    "argon memoryCost below 8 * parallelism": _with(
        algorithm="ARGON2ID", cost=2, memoryCost=8, parallelism=2
    ),
    # ``altchaPow.ts:30``：整体 JSON ≤ 8192。
    "oversized json": json.dumps(
        {"parameters": _gold_parameters("SHA-256", 2, 32), "signature": "x" * 8_200}
    ),
}


@pytest.mark.parametrize("prefix", REJECTED_PREFIXES.values(), ids=list(REJECTED_PREFIXES.keys()))
def test_rejects_out_of_bounds_or_malformed_prefixes(prefix):
    assert validate_altcha_v2(prefix) is False


@pytest.mark.parametrize(
    "prefix", ["", "null", "{}", "[]", "not json", "v2:", base64.b64encode(b"{}").decode()]
)
def test_rejects_values_that_are_not_a_v2_challenge(prefix):
    assert validate_altcha_v2(prefix) is False


def test_explicit_null_optional_fields_are_rejected():
    """源用 ``!== undefined`` 判断：显式 ``null`` 是"提供了但非法"，必须拒绝。"""
    assert not validate_altcha_v2(_with(parallelism=None))
    assert not validate_altcha_v2(_with(expiresAt=None))


def test_missing_optional_fields_keep_the_source_defaults():
    """键缺失才是"没提供"：``parallelism`` 缺省按 1 处理，``expiresAt`` 可缺省。"""
    parameters = _gold_parameters("SHA-256", 2, 32)
    del parameters["parallelism"]
    assert "expiresAt" not in parameters

    assert validate_altcha_v2(_envelope(parameters))
    # ARGON2ID 的 memoryCost 下限同样把缺省的 parallelism 当 1。
    argon = _gold_parameters("ARGON2ID", 2, 8)
    del argon["parallelism"]
    assert validate_altcha_v2(_envelope(argon))


def test_pbkdf2_may_exceed_the_plain_sha_iteration_cap():
    """``altchaPow.ts:79``：10000 次迭代上限只约束非 PBKDF2 的 SHA。"""
    assert validate_altcha_v2(_envelope(_gold_parameters("PBKDF2/SHA-256", 10_001, 32)))


def test_json_floats_without_a_fraction_are_integers_like_in_javascript():
    """JSON 的 ``16.0`` 在 JS 里就是整数；SCRYPT 的按位与前必须先转成 int。"""
    parameters = _gold_parameters("SCRYPT", 16, 1)
    parameters["cost"] = 16.0
    parameters["memoryCost"] = 1.0
    parameters["keyLength"] = 32.0
    assert validate_altcha_v2(_envelope(parameters))

    parameters["cost"] = 3.0
    assert not validate_altcha_v2(_envelope(parameters))


def test_rejection_is_fast_even_for_hostile_memory_costs():
    """校验必须在分配前完成（``altchaPow.ts:27`` 的注释），不能被 2**30 拖住。"""
    started = time.monotonic()
    assert not validate_altcha_v2(REJECTED_PREFIXES["arg memoryCost 2**30"])
    assert time.monotonic() - started < 0.05
