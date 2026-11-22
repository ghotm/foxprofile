"""browser_wall：等待器返回 ok 之后的终态复核。

源实现为 ``trawl/packages/tiers/src/utils/browserWall.ts:15-37``；它回答的问题是
“页面在解法跑完之后是否仍然是一堵墙”。顺序即契约：Anubis → Google sorry →
Cloudflare → Imperva → Akamai → DDoS-Guard → DataDome → DuckDuckGo → HTTP 兜底。
判定阈值来自 ``detect.ts:424-434``（``isBlocked``）与 ``detect.ts:456-503``
（``isChallengeWall`` 及瘦页面阈值）。
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from src.services.challenge.browser_wall import (
    Wall,
    has_anubis_destination_content,
    is_anubis_verification_url,
    is_blocked,
    is_challenge_wall,
    persistent_browser_wall,
)
from src.services.challenge.detect import detect_challenge_type
from tests.challenge.fixtures.akamai import AKAMAI_INTERSTITIAL, AKAMAI_PASSIVE_PAGE
from tests.challenge.fixtures.anubis import ANUBIS_CHALLENGE, ANUBIS_DOCS_PAGE
from tests.challenge.fixtures.cloudflare import (
    CF_CHALLENGE_FORM,
    CF_HEADER_PAGE,
    CF_LEAN_STUB,
    CF_PASSIVE_TELEMETRY,
    CF_TITLE_INTERSTITIAL,
)
from tests.challenge.fixtures.datadome import (
    DATADOME_CAPTCHA,
    DATADOME_HTML_HARD_BLOCK,
    DATADOME_INTERSTITIAL,
    DATADOME_JSON_CAPTCHA,
    DATADOME_JSON_HARD_BLOCK,
    DATADOME_TAGGED_PAGE,
)
from tests.challenge.fixtures.ddos_guard import DDOS_GUARD_INTERSTITIAL
from tests.challenge.fixtures.duckduckgo import (
    DUCKDUCKGO_ANOMALY_CHALLENGE,
    DUCKDUCKGO_SEARCH_PAGE,
)
from tests.challenge.fixtures.imperva import IMPERVA_SCRIPT_WALL

NORMAL_PAGE = "<html><head><title>Example</title></head><body><h1>Hello</h1></body></html>"
URL = "https://example.test/article"


# --------------------------------------------------------------------------- #
# persistent_browser_wall：按源实现的优先级逐项复核
# --------------------------------------------------------------------------- #


def test_cloudflare_wall_survives_the_cookie():
    wall = persistent_browser_wall(CF_CHALLENGE_FORM, URL, {}, 200, "cloudflare-interstitial")
    assert wall == Wall("cloudflare-wall")


def test_cloudflare_header_is_authoritative_even_with_clean_dom():
    wall = persistent_browser_wall(
        CF_HEADER_PAGE, URL, {"cf-mitigated": "challenge"}, 200, "cloudflare-interstitial"
    )
    assert wall == Wall("cloudflare-wall")


@pytest.mark.parametrize("html", [CF_LEAN_STUB, CF_TITLE_INTERSTITIAL])
def test_cloudflare_lean_pages_are_walls(html):
    assert persistent_browser_wall(html, URL, {}, 200, "cloudflare-interstitial") == Wall(
        "cloudflare-wall"
    )


def test_cloudflare_passive_telemetry_is_not_a_wall():
    assert persistent_browser_wall(CF_PASSIVE_TELEMETRY, URL, {}, 200, "none") is None


def test_duckduckgo_anomaly_page_is_always_a_wall():
    wall = persistent_browser_wall(DUCKDUCKGO_ANOMALY_CHALLENGE, URL, {}, 200, "duckduckgo")
    assert wall == Wall("duckduckgo-wall")


def test_duckduckgo_results_page_passes_once_the_anomaly_is_gone():
    # challenge_type 仍是 duckduckgo：复核必须看页面现状，而不是原始分类。
    assert persistent_browser_wall(DUCKDUCKGO_SEARCH_PAGE, URL, {}, 200, "duckduckgo") is None


@pytest.mark.parametrize("html", [DATADOME_JSON_HARD_BLOCK, DATADOME_HTML_HARD_BLOCK])
def test_datadome_hard_block_is_ip_blocked(html):
    assert persistent_browser_wall(html, URL, {}, 200, "datadome") == Wall(
        "ip-blocked", challenge="datadome"
    )


@pytest.mark.parametrize("html", [DATADOME_CAPTCHA, DATADOME_JSON_CAPTCHA])
def test_datadome_slider_is_captcha_required(html):
    assert persistent_browser_wall(html, URL, {}, 200, "datadome") == Wall(
        "captcha-required", challenge="datadome"
    )


def test_datadome_interstitial_is_a_persistent_wall():
    # rt=i 是 Device Check 中间页；等待失败后仍然在，说明它没有自行通过。
    assert persistent_browser_wall(DATADOME_INTERSTITIAL, URL, {}, 200, "datadome") == Wall(
        "datadome-wall", challenge="datadome"
    )


def test_datadome_client_tag_is_not_a_wall():
    assert persistent_browser_wall(DATADOME_TAGGED_PAGE, URL, {}, 200, "none") is None


def test_stale_datadome_response_header_does_not_keep_a_solved_page_blocked():
    # x-dd-b 属于首次响应；求解之后页面已干净，终态复核只看页面现状（与
    # browserWall.ts:34 的 hasDataDomeChallenge(html) 一致，不喂过期响应头）。
    assert persistent_browser_wall(NORMAL_PAGE, URL, {"x-dd-b": "1"}, 200, "datadome") is None


def test_datadome_header_still_classifies_a_fresh_response():
    # 对照：分类阶段（而非终态复核）仍要认这个头。
    assert detect_challenge_type(NORMAL_PAGE, {"x-dd-b": "1"}, 200) == "datadome"


def test_anubis_challenge_page_is_a_wall():
    assert persistent_browser_wall(ANUBIS_CHALLENGE, URL, {}, 200, "anubis") == Wall("anubis-wall")


def test_anubis_verification_url_is_a_wall_even_with_an_empty_document():
    url = "https://example.test/.within.website/x/cmd/anubis/api/pass-challenge?id=1"
    assert persistent_browser_wall("", url, {}, 200, "anubis") == Wall("anubis-wall")


def test_anubis_original_challenge_with_server_error_is_a_wall():
    assert persistent_browser_wall(NORMAL_PAGE, URL, {}, 500, "anubis") == Wall("anubis-wall")


def test_anubis_original_challenge_without_destination_content_is_a_wall():
    shell = "<html><head><title>x</title><script>var a = 1</script></head><body></body></html>"
    assert persistent_browser_wall(shell, URL, {}, 200, "anubis") == Wall("anubis-wall")


def test_anubis_destination_content_passes():
    assert persistent_browser_wall(NORMAL_PAGE, URL, {}, 200, "anubis") is None


def test_anubis_with_missing_status_is_conservatively_a_wall():
    # 偏差：status 缺失时按失败处理（源实现直接比较 status >= 400，None 会抛）。
    assert persistent_browser_wall(NORMAL_PAGE, URL, {}, None, "anubis") == Wall("anubis-wall")


def test_anubis_docs_page_is_not_a_wall():
    assert persistent_browser_wall(ANUBIS_DOCS_PAGE, URL, {}, 200, "none") is None


def test_google_sorry_url_is_a_wall_even_with_an_empty_document():
    url = "https://www.google.com/sorry/index?continue=https://example.test/"
    assert persistent_browser_wall("", url, {}, 200, "none") == Wall("google-sorry-wall")


@pytest.mark.parametrize(
    "url",
    [
        "https://www.google.com/sorryness",
        "https://google.com.evil.test/sorry",
        "https://www.google.com:8443/sorry",
        "https://user:pass@google.com/sorry",
        "not a url",
    ],
)
def test_google_sorry_lookalikes_are_not_walls(url):
    assert persistent_browser_wall(NORMAL_PAGE, url, {}, 200, "none") is None


def test_imperva_wall_is_detected():
    assert persistent_browser_wall(IMPERVA_SCRIPT_WALL, URL, {}, 200, "imperva") == Wall(
        "imperva-wall"
    )


def test_akamai_wall_is_detected():
    assert persistent_browser_wall(AKAMAI_INTERSTITIAL, URL, {}, 200, "akamai") == Wall(
        "akamai-wall"
    )


def test_akamai_passive_page_is_not_a_wall():
    assert persistent_browser_wall(AKAMAI_PASSIVE_PAGE, URL, {}, 200, "none") is None


def test_ddos_guard_wall_is_detected():
    assert persistent_browser_wall(DDOS_GUARD_INTERSTITIAL, URL, {}, 200, "ddos-guard") == Wall(
        "ddos-guard-wall"
    )


def test_normal_page_returns_none():
    assert persistent_browser_wall(NORMAL_PAGE, URL, {}, 200, "none") is None


@pytest.mark.parametrize("status", [0, None])
def test_zero_or_missing_status_does_not_misjudge(status):
    assert persistent_browser_wall(NORMAL_PAGE, URL, {}, status, "none") is None


@pytest.mark.parametrize("html", ["", None, "   "])
@pytest.mark.parametrize("status", [0, None])
def test_empty_html_never_raises(html, status):
    assert persistent_browser_wall(html, URL, {}, status, "none") is None


@pytest.mark.parametrize("headers", [None, {}])
def test_missing_headers_are_accepted(headers):
    assert persistent_browser_wall(NORMAL_PAGE, URL, headers, 200, "none") is None


@pytest.mark.parametrize("status", [403, 429])
def test_http_blocked_status_is_the_last_resort(status):
    assert persistent_browser_wall("", URL, {}, status, "none") == Wall(f"http-{status}")


def test_wall_is_frozen_and_carries_a_reason():
    wall = Wall("cloudflare-wall")
    assert wall.reason == "cloudflare-wall"
    assert wall.challenge is None
    with pytest.raises(FrozenInstanceError):
        wall.reason = "changed"  # type: ignore[misc]


# --------------------------------------------------------------------------- #
# is_blocked：detect.ts:424-434
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("status", [403, 429])
def test_is_blocked_by_status(status):
    assert is_blocked(status, NORMAL_PAGE) is True


@pytest.mark.parametrize("status", [0, 200, 500, None])
def test_is_blocked_ignores_other_statuses(status):
    assert is_blocked(status, NORMAL_PAGE) is False


@pytest.mark.parametrize(
    "html",
    [
        CF_CHALLENGE_FORM,
        IMPERVA_SCRIPT_WALL,
        AKAMAI_INTERSTITIAL,
        DDOS_GUARD_INTERSTITIAL,
        DATADOME_INTERSTITIAL,
        DUCKDUCKGO_ANOMALY_CHALLENGE,
        ANUBIS_CHALLENGE,
    ],
)
def test_is_blocked_by_wall_markup(html):
    assert is_blocked(200, html) is True


def test_is_blocked_accepts_empty_html():
    assert is_blocked(0, "") is False


# --------------------------------------------------------------------------- #
# is_challenge_wall：detect.ts:456-503
# --------------------------------------------------------------------------- #


def test_challenge_wall_none_is_never_a_wall():
    assert is_challenge_wall(200, 10, "none") is False


@pytest.mark.parametrize("status", [403, 429, 503])
def test_challenge_wall_by_http_status(status):
    assert is_challenge_wall(status, 10_000, "altcha") is True


@pytest.mark.parametrize(
    "challenge_type",
    ["akamai", "aws-waf", "datadome", "duckduckgo", "anubis"],
)
def test_challenge_wall_by_type_alone(challenge_type):
    assert is_challenge_wall(200, 10_000, challenge_type) is True


def test_challenge_wall_by_page_markers():
    html = "<html><head><title>Just a moment...</title></head><body></body></html>"
    assert is_challenge_wall(200, 10_000, "altcha", html) is True


@pytest.mark.parametrize(
    ("challenge_type", "threshold"),
    [("cloudflare-interstitial", 3000), ("imperva", 5000), ("ddos-guard", 3000)],
)
def test_challenge_wall_lean_body_thresholds(challenge_type, threshold):
    assert is_challenge_wall(200, threshold - 1, challenge_type) is True
    assert is_challenge_wall(200, threshold, challenge_type) is False


@pytest.mark.parametrize("challenge_type", ["altcha", "friendly-captcha", "cap", "hcaptcha"])
def test_challenge_wall_types_without_threshold_are_never_lean(challenge_type):
    assert is_challenge_wall(200, 1, challenge_type) is False


# --------------------------------------------------------------------------- #
# Anubis 辅助判定（anubis.ts:57-79）
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "url",
    [
        "https://example.test/.within.website/x/cmd/anubis/api/pass-challenge?id=1",
        "https://example.test/.within.website/x/cmd/anubis/api/make-challenge",
    ],
)
def test_anubis_verification_urls(url):
    assert is_anubis_verification_url(url) is True


@pytest.mark.parametrize(
    "url",
    [
        "https://example.test/blog",
        "https://example.test/.within.website/x/cmd/anubis/static/js/main.mjs",
        "",
        None,
        "not a url",
    ],
)
def test_non_verification_urls(url):
    assert is_anubis_verification_url(url) is False


@pytest.mark.parametrize(
    "html",
    [
        "<html><body><p>Hello</p></body></html>",
        "<html><body><img src=x.png></body></html>",
        "<html><body><svg></svg></body></html>",
        "<html><body><canvas></canvas></body></html>",
    ],
)
def test_anubis_destination_content(html):
    assert has_anubis_destination_content(html) is True


@pytest.mark.parametrize(
    "html",
    [
        "",
        "<html></html>",
        "<html><head><title>Challenge</title></head><body></body></html>",
        "<html><body><script>document.write('hello')</script></body></html>",
        "<html><body><style>.a{color:red}</style></body></html>",
        "<html><body><noscript>enable js</noscript></body></html>",
        "<html><body><template>hello</template></body></html>",
        "<html><body><!-- hidden comment --></body></html>",
    ],
)
def test_anubis_missing_destination_content(html):
    assert has_anubis_destination_content(html) is False
