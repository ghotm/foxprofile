"""anubis：挑战页识别、参数提取与 PoW 摘要输入。

源实现为 ``trawl/packages/tiers/src/utils/anubis.ts``（静态识别）与
``utils/nativePow.ts:102-177``（参数提取）；摘要输入对应 Anubis 自身
``main.mjs`` 的 ``randomData + nonce`` 拼接。
"""

from __future__ import annotations

import pytest

from src.services.challenge.anubis import (
    anubis_challenge_params,
    anubis_digest_input,
    is_anubis_page,
)
from tests.challenge.fixtures.anubis import (
    ANUBIS_CHALLENGE,
    ANUBIS_DENIED,
    ANUBIS_DOCS_PAGE,
    ANUBIS_POW_CHALLENGE,
)


@pytest.mark.parametrize("html", [ANUBIS_CHALLENGE, ANUBIS_POW_CHALLENGE, ANUBIS_DENIED])
def test_anubis_walls_are_recognized(html):
    assert is_anubis_page(html) is True


@pytest.mark.parametrize(
    "html",
    [
        ANUBIS_DOCS_PAGE,
        "<p>Anubis weighs the soul of incoming HTTP requests with a proof-of-work challenge.</p>",
        '<a href="https://anubis.techaro.lol/docs">Anubis documentation</a>',
        '<script id="anubis_version" type="application/json">"1.27"</script><p>Documentation</p>',
        '<a href="/.within.website/x/cmd/anubis/static/js/main.mjs">Source</a>',
        "",
    ],
)
def test_anubis_documentation_is_not_a_wall(html):
    assert is_anubis_page(html) is False


def test_anubis_attribute_names_are_case_insensitive():
    html = ANUBIS_CHALLENGE.replace(
        '<script id="anubis_challenge" type="application/json">',
        '<script ID="anubis_challenge" TYPE="application/json">',
    )
    assert is_anubis_page(html) is True


def test_anubis_envelope_after_a_long_preview_is_still_found():
    late = ANUBIS_CHALLENGE.replace("<head>", "<head><!--" + "x" * 70_000 + "-->")
    assert is_anubis_page(late) is True


def test_challenge_params_are_extracted_from_the_envelope():
    params = anubis_challenge_params(ANUBIS_CHALLENGE)
    assert params is not None
    assert params["challenge_id"] == "01a10e95-c33b-7cfd-a8d6-45a71e7139bf"
    assert params["algorithm"] == "metarefresh"
    assert params["difficulty"] == 1
    assert params["random_data"].startswith("ea7ff97b581c1c93")
    assert params["base_prefix"] == ""
    assert params["public_url"] == ""


def test_pow_variant_reports_its_algorithm():
    params = anubis_challenge_params(ANUBIS_POW_CHALLENGE)
    assert params is not None
    assert params["algorithm"] == "fast"
    assert params["difficulty"] == 4


@pytest.mark.parametrize("html", [ANUBIS_DENIED, ANUBIS_DOCS_PAGE, "", "<html></html>"])
def test_challenge_params_are_absent_without_a_valid_envelope(html):
    assert anubis_challenge_params(html) is None


def test_challenge_params_tolerate_malformed_json():
    html = (
        '<script id="anubis_challenge" type="application/json">{not json</script>'
    )
    assert anubis_challenge_params(html) is None


@pytest.mark.parametrize(
    "nonce,expected",
    [
        (0, "deadbeef0"),
        (42, "deadbeef42"),
        ("42", "deadbeef42"),
        (4294967295, "deadbeef4294967295"),
    ],
)
def test_digest_input_concatenates_random_data_and_nonce(nonce, expected):
    params = {"random_data": "deadbeef", "nonce": nonce}
    assert anubis_digest_input(params) == expected


def test_digest_input_matches_the_sha256_protocol_vector():
    # nativePow.test.ts:63-65：response = sha256(`deadbeef${nonce}`)。
    import hashlib

    params = {"random_data": "deadbeef", "nonce": 7}
    digest = hashlib.sha256(anubis_digest_input(params).encode()).hexdigest()
    assert digest == hashlib.sha256(b"deadbeef7").hexdigest()
