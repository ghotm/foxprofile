"""detect：从 HTML、响应头与状态码判定 16 种挑战类型。

判定顺序是契约（``detect.ts:400-422``）：响应头权威信号优先于 DOM 标记，否则
普通页面上的 DataDome / Turnstile 残留会被误判为墙。每条用例都对应源项目
``packages/tiers/tests`` 中的一个断言或反例。
"""

from __future__ import annotations

import pytest

from src.services.challenge.detect import (
    detect_challenge_type,
    get_aws_waf_action,
    get_datadome_action,
    has_aws_waf_captcha,
    has_cloudflare_challenge_header,
    has_embedded_widget_markers,
    is_cloudflare_error_url,
    is_cloudflare_page,
)
from src.services.challenge.types import CHALLENGE_TYPES
from tests.challenge.fixtures.akamai import AKAMAI_INTERSTITIAL, AKAMAI_PASSIVE_PAGE
from tests.challenge.fixtures.anubis import (
    ANUBIS_CHALLENGE,
    ANUBIS_DENIED,
    ANUBIS_DOCS_PAGE,
    ANUBIS_POW_CHALLENGE,
)
from tests.challenge.fixtures.aws_waf import AWS_WAF_CAPTCHA_HTML, AWS_WAF_CHALLENGE_HTML
from tests.challenge.fixtures.cloudflare import (
    CF_CASE_INSENSITIVE_MARKUP,
    CF_CHALLENGE_FORM,
    CF_CHL_OPT_SCRIPT,
    CF_HEADER_PAGE,
    CF_INERT_EXAMPLES,
    CF_LEAN_STUB,
    CF_ORCHESTRATE_SCRIPT,
    CF_PASSIVE_TELEMETRY,
    CF_TITLE_INTERSTITIAL,
    CF_TURNSTILE_MARKUP,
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
from tests.challenge.fixtures.imperva import (
    IMPERVA_CHALLENGES,
    IMPERVA_DOCS,
    IMPERVA_HEADERS,
    IMPERVA_ORDINARY,
)
from tests.challenge.fixtures.pow import (
    ALTCHA_WIDGET_HTML,
    FRIENDLY_CAPTCHA_V2_HTML,
    FRIENDLY_CAPTCHA_WIDGET_HTML,
)
from tests.challenge.fixtures.recaptcha import (
    RECAPTCHA_V2_ANCHOR,
    RECAPTCHA_V2_AND_V3,
    RECAPTCHA_V2_API,
    RECAPTCHA_V2_EXPLICIT,
    RECAPTCHA_V2_SHELL,
    RECAPTCHA_V3_LARGE_PAGE,
    RECAPTCHA_V3_TINY_PAGE,
)

# 合成夹具：cf-error-details 是 CF 错误页的 DOM 标记（cloudflareDetection.test.ts:68）。
CF_ERROR_DETAILS = '<div ID="cf-error-details">Access denied</div>'

# GeeTest 只在页面内 widget 通道处理，源项目没有对应的 ChallengeType。
GEETEST_SDK_PAGE = '<script src="https://static.geetest.com/v4/gt4.js"></script>'
GEETEST_WIDGET_PAGE = (
    '<div class="geetest_holder geetest_slider"><div class="geetest_bg"></div></div>'
)

PLAIN_PAGE = "<html><head><title>Report</title></head><body><p>Quarterly results</p></body></html>"

DETECT_CASES: list[tuple[str, dict[str, str], int | None, str]] = [
    # —— Cloudflare：响应头权威、主动标记、被动 telemetry 反例 ——
    (CF_TITLE_INTERSTITIAL, {}, 200, "cloudflare-interstitial"),
    (CF_HEADER_PAGE, {"CF-Mitigated": "Challenge"}, 200, "cloudflare-interstitial"),
    (CF_HEADER_PAGE, {"cf-mitigated": "  CHALLENGE  "}, 200, "cloudflare-interstitial"),
    (CF_LEAN_STUB, {}, 200, "cloudflare-interstitial"),
    (CF_ERROR_DETAILS, {}, 403, "cloudflare-interstitial"),
    (CF_CHL_OPT_SCRIPT, {}, 200, "cloudflare-interstitial"),
    (CF_CHALLENGE_FORM, {}, 200, "cloudflare-interstitial"),
    (CF_ORCHESTRATE_SCRIPT, {}, 200, "cloudflare-interstitial"),
    (CF_PASSIVE_TELEMETRY, {}, 200, "none"),
    (CF_INERT_EXAMPLES[2], {}, 200, "none"),
    (CF_INERT_EXAMPLES[5], {}, 200, "none"),
    (CF_INERT_EXAMPLES[10], {}, 200, "none"),
    (CF_INERT_EXAMPLES[11], {}, 200, "none"),
    (CF_INERT_EXAMPLES[12], {}, 200, "none"),
    (CF_TURNSTILE_MARKUP[0], {}, 200, "cloudflare-turnstile"),
    (CF_TURNSTILE_MARKUP[2], {}, 200, "cloudflare-turnstile"),
    (CF_TURNSTILE_MARKUP[4], {}, 200, "cloudflare-turnstile"),
    (CF_INERT_EXAMPLES[4], {}, 200, "none"),
    # —— AWS WAF：动作头必须与状态码配对 ——
    ("", {"X-Amzn-Waf-Action": "challenge"}, 202, "aws-waf"),
    ("", {"x-amzn-waf-action": " CAPTCHA "}, 405, "aws-waf"),
    ("", {"x-amzn-waf-action": "challenge"}, 200, "none"),
    ("", {"x-amzn-waf-action": "captcha"}, 202, "none"),
    (AWS_WAF_CHALLENGE_HTML, {}, 200, "aws-waf"),
    (AWS_WAF_CAPTCHA_HTML, {}, 200, "aws-waf"),
    ('<script src="https://x.token.awswaf.com/x/challenge.js"></script>', {}, 200, "none"),
    # —— DataDome：dd 对象、t=bv、x-dd-b、被动 client tag 反例 ——
    (DATADOME_INTERSTITIAL, {}, 403, "datadome"),
    (DATADOME_CAPTCHA, {}, 200, "datadome"),
    (DATADOME_JSON_CAPTCHA, {}, 200, "datadome"),
    (DATADOME_JSON_HARD_BLOCK, {}, 200, "datadome"),
    (DATADOME_HTML_HARD_BLOCK, {}, 403, "datadome"),
    ("", {"X-DD-B": "1"}, 403, "datadome"),
    (DATADOME_TAGGED_PAGE, {}, 200, "none"),
    ("<p>Protected by captcha-delivery.com</p>", {}, 200, "none"),
    # —— DDoS-Guard ——
    (DDOS_GUARD_INTERSTITIAL, {}, 200, "ddos-guard"),
    (
        "<html><title>Books</title><body>Search results</body></html>",
        {"Server": "ddos-guard"},
        200,
        "none",
    ),
    # —— DuckDuckGo ——
    (DUCKDUCKGO_ANOMALY_CHALLENGE, {}, 202, "duckduckgo"),
    (DUCKDUCKGO_SEARCH_PAGE, {}, 200, "none"),
    (
        '<form id="challenge-form" action="/anomaly.js"><div class="anomaly-modal__modal"></div></form>',
        {},
        200,
        "duckduckgo",
    ),
    # —— Anubis（含 HTTP 200 与 DENY 页）——
    (ANUBIS_CHALLENGE, {}, 200, "anubis"),
    (ANUBIS_POW_CHALLENGE, {}, 200, "anubis"),
    (ANUBIS_DENIED, {}, 200, "anubis"),
    (ANUBIS_DOCS_PAGE, {}, 200, "none"),
    # —— ALTCHA / Friendly Captcha ——
    (ALTCHA_WIDGET_HTML, {}, 200, "altcha"),
    ('<script type="module" src="/assets/altcha.mjs"></script>', {}, 200, "altcha"),
    (FRIENDLY_CAPTCHA_WIDGET_HTML, {}, 200, "friendly-captcha"),
    (FRIENDLY_CAPTCHA_V2_HTML, {}, 200, "friendly-captcha"),
    ('<script src="/assets/friendlycaptcha-analytics.js"></script>', {}, 200, "none"),
    # —— Imperva ——
    (IMPERVA_CHALLENGES[0], {}, 200, "imperva"),
    (IMPERVA_CHALLENGES[1], {}, 200, "imperva"),
    (IMPERVA_CHALLENGES[7], {}, 200, "imperva"),
    (IMPERVA_DOCS, {}, 200, "none"),
    (IMPERVA_DOCS, IMPERVA_HEADERS, 200, "none"),
    ("<html><body>Access denied</body></html>", IMPERVA_HEADERS, 403, "imperva"),
    # —— Akamai ——
    (AKAMAI_INTERSTITIAL, {}, 200, "akamai"),
    (AKAMAI_PASSIVE_PAGE, {}, 200, "none"),
    # —— 页面内 captcha widget ——
    ('<div class="h-captcha"></div>', {}, 200, "hcaptcha"),
    ('<script src="https://js.hcaptcha.com/1/api.js"></script>', {}, 200, "hcaptcha"),
    (RECAPTCHA_V2_SHELL, {}, 200, "recaptcha"),
    (RECAPTCHA_V2_API, {}, 200, "recaptcha"),
    (RECAPTCHA_V2_ANCHOR, {}, 200, "recaptcha"),
    (RECAPTCHA_V2_EXPLICIT, {}, 200, "recaptcha"),
    (RECAPTCHA_V2_AND_V3, {}, 200, "recaptcha"),
    (RECAPTCHA_V3_LARGE_PAGE, {}, 200, "none"),
    (RECAPTCHA_V3_TINY_PAGE, {}, 200, "none"),
    ('<cap-widget data-cap-api-endpoint="/api/"></cap-widget>', {}, 200, "cap"),
    ("<cap-widget-demo></cap-widget-demo>", {}, 200, "none"),
    ('<div class="smCaptcha"></div>', {}, 200, "shumei"),
    (
        '<script src="https://castatic.fengkongcloud.cn/pr/v1.0.4/smcp.min.js"></script>',
        {},
        200,
        "shumei",
    ),
    ('<div class="captcha"></div>', {}, 200, "none"),
    # —— GeeTest：没有对应枚举值，交给 embedded 通道 ——
    (GEETEST_SDK_PAGE, {}, 200, "none"),
    (GEETEST_WIDGET_PAGE, {}, 200, "none"),
    # —— 普通页与损坏输入 ——
    (PLAIN_PAGE, {}, 200, "none"),
    ("", {}, 0, "none"),
    ("", {}, None, "none"),
]


@pytest.mark.parametrize("html,headers,status,expected", DETECT_CASES)
def test_detect_challenge_type(html, headers, status, expected):
    assert detect_challenge_type(html, headers, status) == expected


@pytest.mark.parametrize(
    "html",
    [
        "<html><body>Just a moment...</body></html>",
        "<div>unclosed <span>tags",
        "\x00\x01\x02",
        b"<html><body>bytes input</body></html>",
        None,
    ],
)
def test_detect_tolerates_damaged_input(html):
    assert detect_challenge_type(html, {}, None) in CHALLENGE_TYPES


def test_header_signals_outrank_dom_markers():
    # detect.ts:405-407：AWS WAF 最先，其次是 CF 的权威响应头，最后才是 DataDome。
    assert (
        detect_challenge_type(
            DATADOME_INTERSTITIAL,
            {"cf-mitigated": "challenge", "x-amzn-waf-action": "challenge"},
            202,
        )
        == "aws-waf"
    )
    assert detect_challenge_type(DATADOME_INTERSTITIAL, {"CF-Mitigated": "Challenge"}, 403) == (
        "cloudflare-interstitial"
    )
    assert detect_challenge_type(ALTCHA_WIDGET_HTML, {"CF-Mitigated": "Challenge"}, 200) == (
        "cloudflare-interstitial"
    )
    assert detect_challenge_type(DDOS_GUARD_INTERSTITIAL, {"CF-Mitigated": "Challenge"}, 200) == (
        "cloudflare-interstitial"
    )
    assert detect_challenge_type(
        DUCKDUCKGO_ANOMALY_CHALLENGE, {"CF-Mitigated": "Challenge"}, 202
    ) == ("cloudflare-interstitial")
    assert detect_challenge_type(CF_TURNSTILE_MARKUP[0], {"x-dd-b": "1"}, 403) == "datadome"


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://example.test/cdn-cgi/error/1020", True),
        ("https://example.test/?error=1020", True),
        ("https://example.test/?error=1015", True),
        ("https://example.test/?error=1016", False),
        ("https://example.test/article", False),
        ("", False),
    ],
)
def test_is_cloudflare_error_url(url, expected):
    assert is_cloudflare_error_url(url) is expected


@pytest.mark.parametrize(
    "headers,expected",
    [
        ({"cf-mitigated": "challenge"}, True),
        ({"CF-Mitigated": "Challenge"}, True),
        ({"CF-Mitigated": "CHALLENGE "}, True),
        ({"cf-mitigated": "managed"}, False),
        ({"server": "cloudflare"}, False),
        ({}, False),
    ],
)
def test_has_cloudflare_challenge_header(headers, expected):
    assert has_cloudflare_challenge_header(headers) is expected


@pytest.mark.parametrize(
    "html,headers,expected",
    [
        (CF_PASSIVE_TELEMETRY, {}, False),
        (CF_HEADER_PAGE, {"CF-Mitigated": "Challenge"}, True),
        (DDOS_GUARD_INTERSTITIAL, {}, False),
        (ANUBIS_CHALLENGE, {}, False),
        (ALTCHA_WIDGET_HTML, {}, False),
        (PLAIN_PAGE, {}, False),
    ],
)
def test_is_cloudflare_page(html, headers, expected):
    assert is_cloudflare_page(html, headers) is expected


@pytest.mark.parametrize(
    "status,headers,expected",
    [
        (202, {"X-AmZn-WaF-aCtIoN": "Challenge"}, "challenge"),
        (405, {"X-AMZN-WAF-ACTION": "CAPTCHA"}, "captcha"),
        (202, {"x-amzn-waf-action": " captcha "}, None),
        (405, {"x-amzn-waf-action": "challenge"}, None),
        (200, {"x-amzn-waf-action": "challenge"}, None),
        (None, {}, None),
    ],
)
def test_get_aws_waf_action(status, headers, expected):
    assert get_aws_waf_action(status, headers) == expected


def test_has_aws_waf_captcha_requires_the_captcha_script():
    assert has_aws_waf_captcha(AWS_WAF_CAPTCHA_HTML) is True
    assert has_aws_waf_captcha(AWS_WAF_CHALLENGE_HTML) is False
    assert has_aws_waf_captcha("<script>window.gokuProps={}</script>") is False


@pytest.mark.parametrize(
    "html,headers,status,expected",
    [
        (DATADOME_INTERSTITIAL, {}, 403, "interstitial"),
        (DATADOME_CAPTCHA, {}, 200, "captcha"),
        (DATADOME_HTML_HARD_BLOCK, {}, 403, "blocked"),
        (DATADOME_JSON_CAPTCHA, {}, 200, "captcha"),
        (DATADOME_JSON_HARD_BLOCK, {}, 200, "blocked"),
        ("", {"X-DD-B": "2"}, 403, "interstitial"),
        (DATADOME_TAGGED_PAGE, {}, 200, None),
        ("<p>Protected by captcha-delivery.com</p>", {}, 200, None),
        ("", {}, 200, None),
    ],
)
def test_get_datadome_action(html, headers, status, expected):
    assert get_datadome_action(html, headers, status) == expected


@pytest.mark.parametrize(
    "html,expected",
    [
        (GEETEST_SDK_PAGE, True),
        (GEETEST_WIDGET_PAGE, True),
        (RECAPTCHA_V2_SHELL, True),
        (FRIENDLY_CAPTCHA_V2_HTML, False),
        (PLAIN_PAGE, False),
        (
            '<a href="https://google.com/recaptcha/">grecaptcha.render</a>'
            '<a href="https://hcaptcha.com/">hCaptcha</a>'
            '<a href="https://cloudflare.com/turnstile/">cf-turnstile</a>',
            False,
        ),
        (
            '<script type="application/ld+json">'
            '{"example":"grecaptcha.render hcaptcha.render turnstile.render"}</script>',
            False,
        ),
        ('<input name="cf-turnstile-response" value="verified-token">', True),
    ],
)
def test_has_embedded_widget_markers(html, expected):
    assert has_embedded_widget_markers(html) is expected


@pytest.mark.parametrize("html", IMPERVA_ORDINARY)
def test_imperva_ordinary_content_is_not_a_challenge(html):
    assert detect_challenge_type(html, {}, 200) == "none"


@pytest.mark.parametrize("html", IMPERVA_CHALLENGES)
def test_imperva_executable_markup_is_a_challenge(html):
    assert detect_challenge_type(html, {}, 200) == "imperva"


@pytest.mark.parametrize("html", CF_INERT_EXAMPLES)
def test_cloudflare_inert_examples_stay_ordinary(html):
    assert detect_challenge_type(html, {}, 200) == "none"
    assert is_cloudflare_page(html, {}) is False


@pytest.mark.parametrize("html", CF_TURNSTILE_MARKUP)
def test_turnstile_markup_is_detected(html):
    assert detect_challenge_type(html, {}, 200) == "cloudflare-turnstile"


@pytest.mark.parametrize("html", CF_CASE_INSENSITIVE_MARKUP)
def test_cloudflare_attributes_are_case_insensitive(html):
    assert is_cloudflare_page(html, {}) is True


def test_detection_is_pure_and_repeatable():
    # 同一个 HTML 反复判定必须得到相同结果：检测不得污染共享 DOM。
    for html in (DATADOME_INTERSTITIAL, IMPERVA_DOCS, ANUBIS_CHALLENGE, CF_PASSIVE_TELEMETRY):
        first = detect_challenge_type(html, {}, 200)
        second = detect_challenge_type(html, {}, 200)
        assert first == second


def test_unknown_widget_markers_do_not_invent_types():
    # 16 项枚举是契约：任何输入都只能落在 CHALLENGE_TYPES 内。
    for html in (GEETEST_WIDGET_PAGE, IMPERVA_DOCS, RECAPTCHA_V3_LARGE_PAGE, PLAIN_PAGE):
        assert detect_challenge_type(html, {}, 200) in CHALLENGE_TYPES
