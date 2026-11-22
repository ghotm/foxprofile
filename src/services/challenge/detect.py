"""挑战检测层：HTML + 响应头 + 状态码 → ``ChallengeType``。

移植自 ``trawl/packages/tiers/src/utils/detect.ts``（commit 38e4b21）。判定顺序
（``detect.ts:400-422``）属于契约，不是实现细节：

    AWS WAF → Cloudflare 响应头 → DataDome → Turnstile → DDoS-Guard →
    DuckDuckGo → Anubis → ALTCHA → Friendly → Cloudflare 页面 → Imperva →
    Akamai → hCaptcha → reCAPTCHA → Cap → Shumei → none

响应头（``cf-mitigated``、``x-amzn-waf-action``、``x-dd-b``）是权威信号，必须压过
页面上的 widget 标记。反过来，被动 telemetry（``__CF$cv$params``、DataDome 的
``tags.js``、Akamai 的 sensor）在普通页面上大量存在，绝不能单独构成挑战。

``is_cloudflare_error_url`` 属于 URL 类信号，源实现由等待器消费（``challengeWait``），
不在 ``detectChallengeType`` 内——该函数没有 URL 参数。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Literal
from urllib.parse import urljoin, urlsplit

from src.services.challenge import anubis
from src.services.challenge.html_dom import Doc, parse_html
from src.services.challenge.types import ChallengeType

AwsWafAction = Literal["challenge", "captcha"]
DataDomeAction = Literal["interstitial", "captcha", "blocked"]

# 源实现用 ``element.closest(...)`` 排除的“不执行”容器。
_INERT_TAGS = frozenset({"template", "noscript", "textarea", "style"})
# Imperva 的 ``isActive`` 只排除这两个（textarea/style 中的 iframe/script 仍会被看到）。
_IMPERVA_INERT_TAGS = frozenset({"template", "noscript"})

_SCRIPT_TYPE = re.compile(r"(?:module|(?:text|application)/(?:java|ecma)script)")
_EMBEDDED_SCRIPT_TYPE = re.compile(r"(?:module|(?:text|application)/(?:java|ecma)script)")


# --------------------------------------------------------------------------- #
# 通用工具
# --------------------------------------------------------------------------- #


def _as_html(html: str | bytes | bytearray | None) -> str:
    """把检测输入折叠成字符串；损坏输入不得抛异常。"""
    if isinstance(html, (bytes, bytearray)):
        return bytes(html).decode("utf-8", "replace")
    return html or ""


def _fold_headers(headers: Mapping[str, str] | None) -> dict[str, str]:
    """把响应头名折叠成小写；重名时保留第一个（对应源实现的 ``find``）。"""
    folded: dict[str, str] = {}
    if headers:
        for name, value in headers.items():
            key = str(name).strip().lower()
            if key not in folded:
                folded[key] = "" if value is None else str(value)
    return folded


def _header_value(headers: Mapping[str, str] | None, name: str) -> str | None:
    return _fold_headers(headers).get(name.lower())


def _attr(element, name: str) -> str | None:
    value = element.get(name)
    return value if isinstance(value, str) else None


def _text(element) -> str:
    return "".join(element.itertext())


def _iter_elements(doc: Doc):
    for element in doc.raw.iter():
        if isinstance(element.tag, str):
            yield element


def _is_active(element, inert_tags: frozenset[str] = _INERT_TAGS) -> bool:
    """元素自身及祖先都不在 ``inert_tags`` 内（对应 ``closest`` 语义）。"""
    node = element
    while node is not None:
        tag = node.tag
        if isinstance(tag, str) and tag.lower() in inert_tags:
            return False
        node = node.getparent()
    return True


def _script_type_allowed(element) -> bool:
    script_type = (_attr(element, "type") or "").strip().lower()
    return not script_type or _SCRIPT_TYPE.fullmatch(script_type) is not None


def _is_active_script(element) -> bool:
    return _is_active(element) and _script_type_allowed(element)


def _parse_url(reference: str):
    """按浏览器的相对 URL 语义解析；畸形引用返回 ``None``。"""
    try:
        return urlsplit(urljoin("https://example.test/", reference))
    except ValueError:
        return None


# --------------------------------------------------------------------------- #
# Cloudflare
# --------------------------------------------------------------------------- #

_CLOUDFLARE_ERROR_URL = re.compile(r"/cdn-cgi/error/|error=1020|error=1015")
_CLOUDFLARE_CHALLENGE_MARKERS = re.compile(r"_cf_chl_opt|orchestrate/chl_page", re.I)
_CLOUDFLARE_PAGE_MARKERS = re.compile(
    r"just a moment|please wait|checking your browser|attention required|verify you are human"
    r"|(?:cf-)?challenge-running|turnstile-wrapper|challenge-form|cf-error-details"
    r"|__CF\$cv\$params|/cdn-cgi/challenge-platform/",
    re.I,
)
_CLOUDFLARE_CHALLENGE_TITLE = re.compile(
    r"^(?:just a moment|please wait|checking your browser(?: before accessing .*)?"
    r"|attention required|verify you are human)[.!…]*(?:\s*[|-]\s*cloudflare)?$",
    re.I,
)
_CF_CHL_PAGE_SRC = re.compile(r"/cdn-cgi/challenge-platform/.*orchestrate/chl_page", re.I)
_CF_CHL_OPT_ASSIGN = re.compile(r"(?:^|[;{}])\s*(?:window\.)?_cf_chl_opt\s*=\s*\{", re.I)
_CF_CHALLENGE_IDS = re.compile(
    r"^(?:challenge-running|cf-challenge-running|turnstile-wrapper|challenge-form"
    r"|cf-error-details)$",
    re.I,
)
_CF_JSD_MAIN_SRC = re.compile(r"/cdn-cgi/challenge-platform/[^\"']*jsd/main\.js", re.I)

_TURNSTILE_HINT = re.compile(
    r"cf-turnstile|challenges\.cloudflare\.com/turnstile|cdn-cgi/challenge-platform[^\"']*turnstile",
    re.I,
)
# 源实现没有 /i：类名必须逐字为小写的 cf-turnstile。
_TURNSTILE_CLASS = re.compile(r"(?:^|\s)cf-turnstile(?:\s|$)")
_TURNSTILE_CHALLENGE_PATH = re.compile(r"^/cdn-cgi/challenge-platform/.*turnstile", re.I)


def is_cloudflare_error_url(url: str | None) -> bool:
    """URL 是否是 Cloudflare 的硬错误页（错误 1020/1015 或 /cdn-cgi/error/）。"""
    return _CLOUDFLARE_ERROR_URL.search(url or "") is not None


def has_cloudflare_challenge_header(headers: Mapping[str, str] | None = None) -> bool:
    """``cf-mitigated: challenge`` 是 Cloudflare 的权威挑战信号。"""
    value = _header_value(headers, "cf-mitigated")
    return value is not None and value.strip().lower() == "challenge"


def _has_cloudflare_challenge_script(html: str, doc: Doc | None = None) -> bool:
    if not _CLOUDFLARE_CHALLENGE_MARKERS.search(html):
        return False
    root = doc if doc is not None else parse_html(html)
    for script in root.select("script"):
        if not _is_active_script(script):
            continue
        if _CF_CHL_PAGE_SRC.search(_attr(script, "src") or ""):
            return True
        if _CF_CHL_OPT_ASSIGN.search(_text(script)):
            return True
    return False


def is_cloudflare_challenge_title(title: str) -> bool:
    """标题是否是 Cloudflare interstitial 的标准标题。"""
    return _CLOUDFLARE_CHALLENGE_TITLE.fullmatch(title.strip()) is not None


def is_cloudflare_page(html: str, headers: Mapping[str, str] | None = None) -> bool:
    """页面是否是 Cloudflare 挑战/错误页。

    ``headers`` 可选：源实现的 ``isCloudflarePage(html, headers)`` 会先看权威响应头，
    后续等待器与终态复核仍需要这一行为。
    """
    html = _as_html(html)
    if has_cloudflare_challenge_header(headers):
        return True
    # 其他厂商的墙常常复用了 CF 风格的文案，先排除。
    if has_ddos_guard_challenge(html):
        return False
    if has_duckduckgo_challenge(html) or anubis.is_anubis_page(html):
        return False
    if has_altcha(html) or has_friendly_captcha(html):
        return False
    if not _CLOUDFLARE_CHALLENGE_MARKERS.search(html) and not _CLOUDFLARE_PAGE_MARKERS.search(html):
        return False
    doc = parse_html(html)
    for element in doc.select("title"):
        if _is_active(element):
            if is_cloudflare_challenge_title(_text(element)):
                return True
            break
    if _has_cloudflare_challenge_script(html, doc):
        return True
    for element in _iter_elements(doc):
        if _CF_CHALLENGE_IDS.fullmatch(_attr(element, "id") or "") and _is_active(element):
            return True
    # 极简 CF challenge stub：标题与正文都为空，只剩 challenge-platform 的
    # bootstrap 脚本。__CF$cv$params 本身也出现在普通页面的被动 telemetry 里，
    # 所以必须同时限制页面体积（挑战未解决前渲染不出别的内容）。
    if len(html) < 3000:
        for script in doc.select("script"):
            if not _is_active_script(script):
                continue
            if "__CF$cv$params" in _text(script):
                return True
            if _CF_JSD_MAIN_SRC.search(_attr(script, "src") or ""):
                return True
    return False


def has_turnstile(html: str) -> bool:
    """页面是否有活动的 Turnstile widget（惰性示例、JSON 数据不算）。"""
    html = _as_html(html)
    if not _TURNSTILE_HINT.search(html):
        return False
    doc = parse_html(html)
    for element in _iter_elements(doc):
        if not _is_active(element):
            continue
        if _TURNSTILE_CLASS.search(_attr(element, "class") or ""):
            return True
        tag = str(element.tag).lower()
        if tag not in ("script", "iframe"):
            continue
        if tag == "script" and not _is_active_script(element):
            continue
        url = _parse_url(_attr(element, "src") or "")
        if url is None or url.scheme not in ("http", "https"):
            continue
        hostname = (url.hostname or "").lower()
        if hostname == "challenges.cloudflare.com" and url.path.startswith("/turnstile/"):
            return True
        if _TURNSTILE_CHALLENGE_PATH.search(url.path):
            return True
    return False


# --------------------------------------------------------------------------- #
# AWS WAF
# --------------------------------------------------------------------------- #

_AWS_WAF_SCRIPT = {
    "challenge": re.compile(r"token\.awswaf\.com/[^\"']*challenge\.js"),
    "captcha": re.compile(r"token\.awswaf\.com/[^\"']*captcha\.js"),
}
_GOKU_PROPS = re.compile(r"window\.gokuProps")


def get_aws_waf_action(
    status: int | None, headers: Mapping[str, str] | None = None
) -> AwsWafAction | None:
    """``x-amzn-waf-action`` 只有与对应状态码配对时才是权威信号。"""
    action = _header_value(headers, "x-amzn-waf-action")
    action = action.strip().lower() if action is not None else None
    if status == 202 and action == "challenge":
        return "challenge"
    if status == 405 and action == "captcha":
        return "captcha"
    return None


def has_aws_waf_challenge(
    html: str,
    headers: Mapping[str, str] | None = None,
    status: int | None = None,
) -> bool:
    """AWS WAF JavaScript challenge 中间页。"""
    if get_aws_waf_action(status, headers) == "challenge":
        return True
    html = _as_html(html)
    return (
        _GOKU_PROPS.search(html) is not None
        and _AWS_WAF_SCRIPT["challenge"].search(html) is not None
    )


def has_aws_waf_captcha(
    html: str,
    headers: Mapping[str, str] | None = None,
    status: int | None = None,
) -> bool:
    """AWS WAF CAPTCHA 中间页。"""
    if get_aws_waf_action(status, headers) == "captcha":
        return True
    html = _as_html(html)
    return (
        _GOKU_PROPS.search(html) is not None and _AWS_WAF_SCRIPT["captcha"].search(html) is not None
    )


# --------------------------------------------------------------------------- #
# DataDome
# --------------------------------------------------------------------------- #

_DATADOME_HOST = re.compile(r"captcha-delivery\.com", re.I)
_DD_OBJECT = re.compile(r"\bdd\s*=\s*\{", re.I)
_DD_RT = re.compile(r"[\"']rt[\"']\s*:\s*[\"']([^\"']*)[\"']", re.I)
_DD_T = re.compile(r"[\"']t[\"']\s*:\s*[\"']([^\"']*)[\"']", re.I)
_DD_HARD_BLOCK_QUERY = re.compile(r"[?&]t=bv\b", re.I)
_DD_INTERSTITIAL_PATH = re.compile(r"/interstitial/", re.I)
_DD_I_JS = re.compile(r"src=[\"'][^\"']*/i\.js", re.I)
_DD_CAPTCHA_PATH = re.compile(r"/captcha/", re.I)
_DD_C_JS = re.compile(r"src=[\"'][^\"']*/c\.js", re.I)

# 从 dd 对象起点向后读取的窗口：rt / t 总在最前面几个字段里。
_DD_WINDOW = 600


def get_datadome_action(
    html: str,
    headers: Mapping[str, str] | None = None,
    status: int | None = None,
) -> DataDomeAction | None:
    """DataDome 墙的变体：``interstitial`` / ``captcha`` / ``blocked``。

    ``js.datadome.co/tags.js`` 是每个普通页面都有的被动 telemetry，不是标记；
    只有 captcha-delivery.com 的挑战路径、内联 ``dd`` 对象与 ``x-dd-b`` 才算。
    """
    html = _as_html(html)
    if _DATADOME_HOST.search(html):
        match = _DD_OBJECT.search(html)
        window = html[match.start() : match.start() + _DD_WINDOW] if match else None
        # 同一窗口只扫描一次，避免每个字段都重复 search 一遍。
        block_match = _DD_T.search(window) if window else None
        rt_match = _DD_RT.search(window) if window else None
        # t=bv 是硬拦截（Access denied）：没有任何 widget 能清掉它。
        hard_block = block_match.group(1) if block_match else None
        if (hard_block or "").lower() == "bv" or _DD_HARD_BLOCK_QUERY.search(html):
            return "blocked"
        rt = rt_match.group(1) if rt_match else None
        if (rt or "").lower() == "i":
            return "interstitial"
        if (rt or "").lower() == "c":
            return "captcha"
        if _DD_INTERSTITIAL_PATH.search(html) or _DD_I_JS.search(html):
            return "interstitial"
        if _DD_CAPTCHA_PATH.search(html) or _DD_C_JS.search(html):
            return "captcha"
    # 仅响应头：x-dd-b 只出现在 DataDome 自己生成的响应上；变体未知，按
    # interstitial 升级到浏览器再分类。不要放宽到 x-datadome（普通页也有）。
    if _header_value(headers, "x-dd-b") is not None:
        return "interstitial"
    return None


def has_data_dome_challenge(
    html: str,
    headers: Mapping[str, str] | None = None,
    status: int | None = None,
) -> bool:
    return get_datadome_action(html, headers, status) is not None


def has_data_dome_captcha(
    html: str,
    headers: Mapping[str, str] | None = None,
    status: int | None = None,
) -> bool:
    return get_datadome_action(html, headers, status) == "captcha"


# --------------------------------------------------------------------------- #
# DDoS-Guard / DuckDuckGo / Anubis
# --------------------------------------------------------------------------- #

_DDOS_GUARD_JS = re.compile(r"/\.well-known/ddos-guard/js-challenge/", re.I)
_DDOS_GUARD_IDS = re.compile(
    r"id=[\"']ddg-l10n-(title|description)[\"']|id=[\"']ddg-img-loading[\"']", re.I
)
_DDOS_GUARD_CHECK = re.compile(r"check\.ddos-guard\.net/check\.js", re.I)


def has_ddos_guard_challenge(html: str, headers: Mapping[str, str] | None = None) -> bool:
    """DDoS-Guard 的 JS interstitial 标记。

    厂商的 ``Server`` 头与裸域名提及在普通页面上也常见，故意不算。
    """
    html = _as_html(html)
    if _DDOS_GUARD_JS.search(html):
        return True
    if _DDOS_GUARD_IDS.search(html):
        return True
    return _DDOS_GUARD_CHECK.search(html) is not None


_DUCK_PROVIDER_ENDPOINT = re.compile(
    r"(?:action|src)=[\"'](?:https?:)?//(?:html\.)?duckduckgo\.com/anomaly\.js(?:[?\"'])", re.I
)
_DUCK_ANOMALY_ENDPOINT = re.compile(r"(?:action|src)=[\"'][^\"']*/anomaly\.js(?:[?\"'])", re.I)
_DUCK_CHALLENGE_FORM = re.compile(r"id=[\"']challenge-form[\"']", re.I)
_DUCK_ANOMALY_MODAL = re.compile(
    r"data-testid=[\"']anomaly-modal[\"']|class=[\"'][^\"']*\banomaly-modal(?:\b|__)", re.I
)


def has_duckduckgo_challenge(html: str, headers: Mapping[str, str] | None = None) -> bool:
    """DuckDuckGo anomaly 图片验证墙。

    只认厂商端点，或同时具备三个结构标记（anomaly.js + challenge-form +
    anomaly-modal）；每个通用标记单独出现都可能属于普通应用页面。
    """
    html = _as_html(html)
    if _DUCK_PROVIDER_ENDPOINT.search(html):
        return True
    return bool(
        _DUCK_ANOMALY_ENDPOINT.search(html)
        and _DUCK_CHALLENGE_FORM.search(html)
        and _DUCK_ANOMALY_MODAL.search(html)
    )


def has_anubis_challenge(html: str) -> bool:
    """Anubis 墙（可能返回 HTTP 200，只看页面结构）。"""
    return anubis.is_anubis_page(_as_html(html))


# --------------------------------------------------------------------------- #
# ALTCHA / Friendly Captcha / Cap / hCaptcha / reCAPTCHA / Shumei
# --------------------------------------------------------------------------- #

_ALTCHA_COMPONENT = re.compile(r"<altcha-widget\b", re.I)
_ALTCHA_FIELD = re.compile(r"<input\b[^>]*\bname\s*=\s*[\"']altcha[\"']", re.I)
_ALTCHA_SCRIPT = re.compile(r"<script\b[^>]*\baltcha(?:[-_]widget)?(?:\.min)?\.[cm]?js\b", re.I)


def has_altcha(html: str) -> bool:
    """ALTCHA Web Component、它生成的表单字段，或它的 widget 脚本。"""
    html = _as_html(html)
    return bool(
        _ALTCHA_COMPONENT.search(html) or _ALTCHA_FIELD.search(html) or _ALTCHA_SCRIPT.search(html)
    )


_FRIENDLY_CLASS = re.compile(r"<[^>]+\bclass\s*=\s*[\"'][^\"']*\bfrc-captcha\b[^\"']*[\"']", re.I)
_FRIENDLY_FIELD = re.compile(
    r"<input\b[^>]*\bname\s*=\s*[\"']frc-captcha-(?:solution|response)[\"']", re.I
)
_FRIENDLY_IFRAME = re.compile(
    r"<iframe\b[^>]*\bsrc\s*=\s*[\"'][^\"']*"
    r"(?:frcapi\.com|friendlycaptcha\.[^/\"']+)[^\"']*/(?:captcha/)?widget\b",
    re.I,
)


def has_friendly_captcha(html: str) -> bool:
    """Friendly Captcha v1/v2 的挂载点、托管字段或 widget iframe。"""
    html = _as_html(html)
    return bool(
        _FRIENDLY_CLASS.search(html)
        or _FRIENDLY_FIELD.search(html)
        or _FRIENDLY_IFRAME.search(html)
    )


_CAP_COMPONENT = re.compile(r"<cap-widget(?=[\s/>])", re.I)


def has_cap_challenge(html: str) -> bool:
    """Cap PoW Web Component（``<cap-widget-demo>`` 之类不算）。"""
    return _CAP_COMPONENT.search(_as_html(html)) is not None


_HCAPTCHA_MARKUP = re.compile(r"class=\"h-captcha\"|hcaptcha\.com/1/api", re.I)


def has_hcaptcha(html: str) -> bool:
    html = _as_html(html)
    return _HCAPTCHA_MARKUP.search(html) is not None


_RECAPTCHA_SCRIPT = re.compile(
    r"(?:google\.com|recaptcha\.net)/recaptcha/(?:api|enterprise)\.js(?:\?[^\"'\s<>]*)?", re.I
)
_RECAPTCHA_V2_SHELL = re.compile(
    r"class\s*=\s*[\"'][^\"']*\bg-recaptcha\b|recaptcha/(?:api2|enterprise)/(?:anchor|bframe)",
    re.I,
)
_RECAPTCHA_RENDER = re.compile(r"[?&](?:amp;)?render=([^&]*)", re.I)


def has_recaptcha(html: str) -> bool:
    """reCAPTCHA v2 shell 或 v2 模式的 API 脚本。

    带 sitekey 的 ``render=...`` 是 v3，普通页面常为表单加载，不构成挑战。
    """
    html = _as_html(html)
    if _RECAPTCHA_V2_SHELL.search(html):
        return True
    for match in _RECAPTCHA_SCRIPT.finditer(html):
        render = _RECAPTCHA_RENDER.search(match.group(0))
        if render is None or render.group(1).lower() in ("explicit", "onload"):
            return True
    return False


_SHUMEI_HINT = re.compile(r"shumei_captcha_wrapper|smCaptcha|sm-captcha|smcp|initSMCaptcha", re.I)
_SHUMEI_SRC = re.compile(r"/smcp(?:\.min)?\.js(?:[?#]|$)", re.I)
_SHUMEI_INIT = re.compile(r"\binitSMCaptcha\s*\(")


def has_shumei(html: str) -> bool:
    """数美 widget 的挂载点、SDK 脚本或初始化调用（文档提及不算）。"""
    html = _as_html(html)
    if not _SHUMEI_HINT.search(html):
        return False
    doc = parse_html(html)
    if any(
        _is_active(element)
        for element in doc.select(".shumei_captcha_wrapper, .smCaptcha, .sm-captcha")
    ):
        return True
    for script in doc.select("script"):
        if not _is_active_script(script):
            continue
        if _SHUMEI_SRC.search(_attr(script, "src") or ""):
            return True
        if _SHUMEI_INIT.search(_text(script)):
            return True
    return False


# --------------------------------------------------------------------------- #
# Imperva
# --------------------------------------------------------------------------- #

_IMPERVA_HINT = re.compile(
    r"_incapsula_resource|reese84|___utmvc|visid_incap_|incap_ses_|nlbi_"
    r"|incapsula incident id",
    re.I,
)
_IMPERVA_TITLE = re.compile(r"<title[^>]*>\s*Pardon Our Interruption\s*</title>", re.I)
_IMPERVA_BOT_TEXT = re.compile(
    r"something about your browser made us think you were a bot"
    r"|pardon our interruption[^<]*imperva",
    re.I,
)
_IMPERVA_ERROR_TITLE = re.compile(r"^(?:request unsuccessful|access denied)\b", re.I)
_IMPERVA_INCIDENT_ID = re.compile(r"incapsula incident id\s*:\s*\d", re.I)
_INCAPSULA_RESOURCE_PATH = re.compile(r"(?:^|/)_incapsula_resource(?:/|$)", re.I)
_REESE84_ASSIGN = re.compile(r"\b(?:window\.)?reese84\s*=", re.I)
_DOCUMENT_COOKIE = re.compile(r"\bdocument\.cookie\s*=", re.I)
_IMPERVA_COOKIE_NAMES = re.compile(r"reese84|___utmvc|visid_incap_|incap_ses_|nlbi_", re.I)


def has_imperva_challenge(
    html: str,
    headers: Mapping[str, str] | None = None,
    status: int | None = None,
) -> bool:
    """Imperva/Incapsula 挑战：活动 iframe、sensor 脚本或错误响应。

    CDN 身份响应头与 cookie 名在普通页面和文档里也会出现，必须配合错误状态码
    或可执行标记才成立。
    """
    html = _as_html(html)
    from_imperva = _header_value(headers, "x-iinfo") is not None or bool(
        re.search(r"incapsula", _header_value(headers, "x-cdn") or "", re.I)
    )
    if from_imperva and status in (403, 429, 503):
        return True
    if _IMPERVA_TITLE.search(html) and _IMPERVA_BOT_TEXT.search(html):
        return True
    if not _IMPERVA_HINT.search(html):
        return False
    doc = parse_html(html)

    def is_resource(src: str | None) -> bool:
        url = _parse_url(src) if src else None
        if url is None or url.scheme not in ("http", "https"):
            return False
        return _INCAPSULA_RESOURCE_PATH.search(url.path) is not None

    for frame in doc.select("iframe"):
        if _is_active(frame, _IMPERVA_INERT_TAGS) and is_resource(_attr(frame, "src")):
            return True

    title = doc.select("title")[:1]
    title_text = _text(title[0]).strip() if title else ""
    body = doc.select("body")[:1]
    body_text = _text(body[0]) if body else ""
    if _IMPERVA_ERROR_TITLE.search(title_text) and _IMPERVA_INCIDENT_ID.search(body_text):
        return True

    has_sensor = False
    for script in doc.select("script"):
        if not _is_active(script, _IMPERVA_INERT_TAGS) or not _script_type_allowed(script):
            continue
        if is_resource(_attr(script, "src")):
            has_sensor = True
            break
        code = _text(script)
        if _REESE84_ASSIGN.search(code) or (
            _DOCUMENT_COOKIE.search(code) and _IMPERVA_COOKIE_NAMES.search(code)
        ):
            has_sensor = True
            break
    if not has_sensor:
        return False
    if has_challenge_wall_markers(html):
        return True
    # 脚本大小随混淆程度变化；可见内容才能区分 bootstrap 与带被动 sensor 的文章。
    for element in doc.select("head, script, style, template, noscript"):
        element.drop_tree()
    text = re.sub(r"\s+", " ", _text(doc.raw)).strip()
    return len(text) < 200


# --------------------------------------------------------------------------- #
# Akamai
# --------------------------------------------------------------------------- #

_AKAMAI_DOM = re.compile(
    r"id=[\"']?sec-if-cpt-container|class=[\"'][^\"']*behavioral-content"
    r"|sec-bc-tile|scf-akamai-logo",
    re.I,
)
_AKAMAI_VERIFY_PATH = re.compile(r"/_sec/(cp_challenge|verify)/", re.I)
_AKAMAI_BOOTSTRAP = re.compile(r"progress-button|behavioral|sec-cpt", re.I)


def has_akamai_challenge(html: str, headers: Mapping[str, str] | None = None) -> bool:
    """Akamai Bot Manager 的 Behavioral Detection interstitial。

    DOM 标记只属于挑战页，无需体积门槛；sensor bootstrap 兜底则限制在
    ``< 3500`` 字符，避免把携带被动 telemetry 的完整页面判成墙。
    """
    html = _as_html(html)
    if _AKAMAI_DOM.search(html):
        return True
    if _AKAMAI_VERIFY_PATH.search(html):
        return True
    return (
        len(html) < 3500
        and "akamai.com" in html.lower()
        and _AKAMAI_BOOTSTRAP.search(html) is not None
    )


# --------------------------------------------------------------------------- #
# 墙标记与页面内 widget
# --------------------------------------------------------------------------- #

_WALL_TITLE = re.compile(
    r"<title\b[^>]*>(?:[^<]*[-|\u2013\u2014:]\s*)?"
    r"(?:captcha|challenge|security\s*check|human\s*verification|bot\s*verification"
    r"|just\s*a\s*moment|attention\s*required)\b",
    re.I,
)
_WALL_TEXT = re.compile(
    r"(?:enable\s+javascript|javascript\s+is\s+required)\s+to\s+complete\s+this\s+challenge",
    re.I,
)


def has_challenge_wall_markers(html: str) -> bool:
    """标题或文案是否明确写着“这是验证墙”。"""
    html = _as_html(html)
    return bool(_WALL_TITLE.search(html) or _WALL_TEXT.search(html))


# widgetMarkup.ts：只认挂载点或可执行的 SDK 引用，文档里的品牌名不算。
_EMBEDDED_TURNSTILE_MARKUP = (
    '.cf-turnstile, #cf-turnstile, input[name="cf-turnstile-response"], '
    'iframe[src*="challenges.cloudflare.com"], iframe[src*="cdn-cgi/challenge-platform"]'
)
_EMBEDDED_RECAPTCHA_MARKUP = (
    '.g-recaptcha, input[name="g-recaptcha-response"], iframe[src*="recaptcha"]'
)
_EMBEDDED_HCAPTCHA_MARKUP = (
    '.h-captcha, input[name="h-captcha-response"], iframe[src*="hcaptcha.com"]'
)
_TURNSTILE_SDK_SOURCE = re.compile(r"(?:cloudflare\.com/turnstile|turnstile[^/]*\.js)", re.I)
_TURNSTILE_SDK_CODE = re.compile(r"\bturnstile\s*(?:\.|\[)")
_RECAPTCHA_SDK_SOURCE = re.compile(
    r"(?:google\.com/recaptcha|recaptcha\.net/|recaptcha[^/]*\.js)", re.I
)
_RECAPTCHA_SDK_CODE = re.compile(r"\bgrecaptcha\s*(?:\.|\[)")
_HCAPTCHA_SDK_SOURCE = re.compile(r"(?:hcaptcha\.com/|hcaptcha[^/]*\.js)", re.I)
_HCAPTCHA_SDK_CODE = re.compile(r"\bhcaptcha\s*(?:\.|\[)")
_GEETEST_SDK_SOURCE = re.compile(r"geetest", re.I)
_GEETEST_SDK_CODE = re.compile(r"\binitGeetest(?:4)?\s*\(")
# geetest.ts 的 WIDGET_ENTRY：验证按钮与拼图入口，不含文档里常见的 icon-geetest。
_EMBEDDED_GEETEST_MARKUP = (
    'div[aria-label="Click to verify"], .geetest_btn_click, .geetest_wind_style, '
    ".geetest_radar_tip, .gt_ajax_tip, .geetest_slider_button, .gt_slider_knob, "
    ".geetest_bg, .geetest_canvas_bg, .gt_cut_bg"
)


def _embedded_script_allowed(element) -> bool:
    # widgetMarkup.ts 先按分号截断再比较，因此带 charset 的 script 仍算数。
    script_type = (_attr(element, "type") or "").split(";")[0].strip().lower()
    return not script_type or _EMBEDDED_SCRIPT_TYPE.fullmatch(script_type) is not None


def has_embedded_widget_markers(html: str) -> bool:
    """页面是否值得等待页面内 captcha widget（懒加载的 SDK 也算）。

    覆盖 Turnstile / reCAPTCHA / hCaptcha（``widgetMarkup.ts``），外加 GeeTest：
    源项目的 ``ChallengeType`` 没有 geetest，它只在页面内 solver 通道处理。
    """
    html = _as_html(html)
    doc = parse_html(html)
    scripts = [script for script in doc.select("script") if _embedded_script_allowed(script)]
    sources = "\n".join(_attr(script, "src") or "" for script in scripts)
    code = "\n".join(_text(script) for script in scripts)
    if doc.has(_EMBEDDED_TURNSTILE_MARKUP):
        return True
    if _TURNSTILE_SDK_SOURCE.search(sources) or _TURNSTILE_SDK_CODE.search(code):
        return True
    if doc.has(_EMBEDDED_RECAPTCHA_MARKUP):
        return True
    if _RECAPTCHA_SDK_SOURCE.search(sources) or _RECAPTCHA_SDK_CODE.search(code):
        return True
    if doc.has(_EMBEDDED_HCAPTCHA_MARKUP):
        return True
    if _HCAPTCHA_SDK_SOURCE.search(sources) or _HCAPTCHA_SDK_CODE.search(code):
        return True
    if doc.has(_EMBEDDED_GEETEST_MARKUP):
        return True
    return bool(_GEETEST_SDK_SOURCE.search(sources) or _GEETEST_SDK_CODE.search(code))


# --------------------------------------------------------------------------- #
# 分类入口
# --------------------------------------------------------------------------- #


def detect_challenge_type(
    html: str | bytes | None,
    headers: Mapping[str, str] | None = None,
    status: int | None = None,
) -> ChallengeType:
    """把一次响应分类成 16 种挑战类型之一。

    顺序逐字照 ``detect.ts:405-421``：任何调整都会改变优先级语义，尤其是
    ``cf-mitigated`` 必须压过 DataDome/Turnstile 等 DOM 标记。
    """
    html = _as_html(html)
    if has_aws_waf_challenge(html, headers, status) or has_aws_waf_captcha(html, headers, status):
        return "aws-waf"
    if has_cloudflare_challenge_header(headers):
        return "cloudflare-interstitial"
    if has_data_dome_challenge(html, headers, status):
        return "datadome"
    if has_turnstile(html):
        return "cloudflare-turnstile"
    if has_ddos_guard_challenge(html, headers):
        return "ddos-guard"
    if has_duckduckgo_challenge(html, headers):
        return "duckduckgo"
    if has_anubis_challenge(html):
        return "anubis"
    if has_altcha(html):
        return "altcha"
    if has_friendly_captcha(html):
        return "friendly-captcha"
    if is_cloudflare_page(html, headers):
        return "cloudflare-interstitial"
    if has_imperva_challenge(html, headers, status):
        return "imperva"
    if has_akamai_challenge(html, headers):
        return "akamai"
    if has_hcaptcha(html):
        return "hcaptcha"
    if has_recaptcha(html):
        return "recaptcha"
    if has_cap_challenge(html):
        return "cap"
    if has_shumei(html):
        return "shumei"
    return "none"
