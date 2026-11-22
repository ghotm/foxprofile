"""终态复核：等待器返回 ok 之后，页面到底还算不算一堵墙。

源实现是 ``trawl/packages/tiers/src/utils/browserWall.ts:15-37``；它回答的问题
是"解法跑完之后墙还在不在"。判定顺序即契约，与源实现逐条对齐：Anubis →
Google sorry → Cloudflare → Imperva → Akamai → DDoS-Guard → DataDome →
DuckDuckGo → HTTP 兜底。

另外把 ``detect.ts:424-434``（``isBlocked``）与 ``detect.ts:456-503``
（``isChallengeWall`` 与瘦页面阈值）一起移植过来：等待器需要它们判断
"拿到的响应是墙，还是恰好带了 widget 的普通页"。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

from .detect import (
    _as_html,
    get_datadome_action,
    has_akamai_challenge,
    has_anubis_challenge,
    has_ddos_guard_challenge,
    has_duckduckgo_challenge,
    has_imperva_challenge,
    is_cloudflare_page,
)
from .types import ChallengeType

# 数据中心的 Google 搜索域名：只有这些域名下的 /sorry 才是验证页。
_GOOGLE_SORRY_HOSTS = frozenset(
    {"google.com", "www.google.com", "ipv4.google.com", "ipv6.google.com"}
)
_ANUBIS_VERIFICATION_PATH = re.compile(r"/\.within\.website/x/cmd/anubis/api/")

# 计算"目标内容"前要整块删掉的部分：head、注释、以及不会渲染的标签。
# 与 ``anubis.ts:69-72`` 的正则一一对应（``[\s\S]`` 换成 Python 的 ``[\s\S]``）。
_INERT_BLOCK = re.compile(
    r"<head\b[^>]*>[\s\S]*?</head\s*>"
    r"|<!--[\s\S]*?-->"
    r"|<(script|style|noscript|template)\b[^>]*>[\s\S]*?</\1\s*>",
    re.I,
)
_MEDIA_TAG = re.compile(r"<(?:img|svg|canvas|video|audio|iframe|embed|object)\b", re.I)
_ANY_TAG = re.compile(r"<[^>]*>")

# detect.ts:456-467：标题里出现挑战类词汇，或"启用 JS 才能完成验证"的提示语。
_CHALLENGE_TITLE = re.compile(
    r"<title\b[^>]*>(?:[^<]*[-|\u2013\u2014:]\s*)?"
    r"(?:captcha|challenge|security\s*check|human\s*verification|bot\s*verification"
    r"|just\s*a\s*moment|attention\s*required)\b",
    re.I,
)
_JS_REQUIRED_HINT = re.compile(
    r"(?:enable\s+javascript|javascript\s+is\s+required)\s+to\s+complete\s+this\s+challenge",
    re.I,
)

# 瘦页面阈值（detect.ts:451-455）。没有条目的类型不按体积判墙，只靠 4xx/5xx。
_LEAN_BODY_THRESHOLDS: dict[str, int] = {
    "cloudflare-interstitial": 3000,
    "imperva": 5000,
    "ddos-guard": 3000,
}

# 这些类型从不与真实内容同时出现，类型本身即可定案（源实现的注释如此）。
_WALL_BY_TYPE = frozenset({"akamai", "aws-waf", "datadome", "duckduckgo", "anubis"})


@dataclass(frozen=True)
class Wall:
    """复核结果。``reason`` 用于日志与调用方分支，``challenge`` 标明厂商。"""

    reason: str
    challenge: Literal["datadome"] | None = None


def is_anubis_verification_url(url: str | None) -> bool:
    """URL 是否指向 Anubis 的验证接口（提交 challenge 的那一步）。

    ``urlsplit`` 对绝大多数畸形串是宽松的（返回空 path）；只有非法 IPv6
    权限段（如 ``http://[::1``）才抛 ValueError，这里兜住它。
    """
    if not url:
        return False
    try:
        path = urlsplit(url).path
    except ValueError:
        return False
    return _ANUBIS_VERIFICATION_PATH.search(path) is not None


def has_anubis_destination_content(html: str | None) -> bool:
    """页面是否已经渲染出目标内容。

    与 ``anubis.ts:69-79`` 等价：删掉 head、注释与惰性标签后，只要还有可见
    文本，或存在图片/画布/媒体元素，就算拿到了目标页。``<title>`` 与脚本内容
    不能当作文案，否则挑战页本身也会被判为"已通过"。
    """
    body = _INERT_BLOCK.sub("", _as_html(html))
    if _MEDIA_TAG.search(body):
        return True
    return _ANY_TAG.sub("", body).strip() != ""


def has_challenge_wall_markers(html: str | None) -> bool:
    """页面是否带有通用墙标记（挑战标题、JS 必需提示）。"""
    text = _as_html(html)
    return bool(_CHALLENGE_TITLE.search(text) or _JS_REQUIRED_HINT.search(text))


def is_blocked(status: int | None, html: str | None) -> bool:
    """``detect.ts:424-434`` 的 HTTP 层判定：4xx 或墙标记。

    这是最后的兜底，不区分厂商；厂商优先级由 ``persistent_browser_wall`` 负责。
    """
    if status in (403, 429):
        return True
    html = _as_html(html)
    if is_cloudflare_page(html, {}):
        return True
    if has_imperva_challenge(html):
        return True
    if has_akamai_challenge(html):
        return True
    if has_ddos_guard_challenge(html):
        return True
    if get_datadome_action(html) is not None:
        return True
    if has_duckduckgo_challenge(html):
        return True
    return has_anubis_challenge(html)


def is_challenge_wall(
    status: int | None,
    body_length: int,
    challenge_type: ChallengeType,
    html: str | None = None,
) -> bool:
    """响应是"墙"还是"恰好带 captcha widget 的普通页"。

    判定顺序照 ``detect.ts:481-503``：4xx/5xx → 类型本身定案 → 通用墙标记 →
    瘦页面阈值。``none`` 永远不是墙。
    """
    if challenge_type == "none":
        return False
    if status in (403, 429, 503):
        return True
    if challenge_type in _WALL_BY_TYPE:
        return True
    if html and has_challenge_wall_markers(html):
        return True
    threshold = _LEAN_BODY_THRESHOLDS.get(challenge_type)
    return threshold is not None and body_length < threshold


def _is_google_sorry_url(url: str | None) -> bool:
    """``googleSorry.ts``：只有 https/http、无端口、无凭据的 Google 搜索域名。"""
    if not url:
        return False
    try:
        target = urlsplit(url)
    except ValueError:
        return False
    host = (target.hostname or "").rstrip(".")
    return (
        target.scheme in ("https", "http")
        and target.port is None
        and target.username is None
        and target.password is None
        and host in _GOOGLE_SORRY_HOSTS
        and (target.path == "/sorry" or target.path.startswith("/sorry/"))
    )


def persistent_browser_wall(
    html: str | None,
    url: str | None,
    headers: dict[str, str] | None,
    status: int | None,
    original_challenge: ChallengeType,
) -> Wall | None:
    """解法跑完之后仍存在的墙；``None`` 表示页面已通过。

    顺序与 ``browserWall.ts:23-37`` 一致。Anubis 单独处理：即使页面看起来
    干净，只要原始分类是 Anubis 而响应失败、或缺少目标内容，就仍算墙。
    """
    html = _as_html(html)

    if has_anubis_challenge(html) or is_anubis_verification_url(url):
        return Wall("anubis-wall")
    if original_challenge == "anubis" and (
        status is None or status >= 400 or not has_anubis_destination_content(html)
    ):
        return Wall("anubis-wall")

    if _is_google_sorry_url(url):
        return Wall("google-sorry-wall")
    if is_cloudflare_page(html, headers):
        return Wall("cloudflare-wall")
    if has_imperva_challenge(html):
        return Wall("imperva-wall")
    if has_akamai_challenge(html):
        return Wall("akamai-wall")
    if has_ddos_guard_challenge(html):
        return Wall("ddos-guard-wall")

    # 终态复核只信页面现状：源实现这里是 ``hasDataDomeChallenge(html)``，
    # 内部用空 headers。原始响应头在求解之后已经过期（``x-dd-b`` 仍留在
    # 首次响应上），拿它参与判定会把已通过的页面误判成墙。
    datadome = get_datadome_action(html)
    if datadome == "blocked":
        # t=bv 是硬拦截：没有任何 widget 能清掉它。
        return Wall("ip-blocked", challenge="datadome")
    if datadome == "captcha":
        return Wall("captcha-required", challenge="datadome")
    if datadome == "interstitial":
        return Wall("datadome-wall", challenge="datadome")

    if has_duckduckgo_challenge(html):
        return Wall("duckduckgo-wall")
    if is_blocked(status, html):
        return Wall(f"http-{status}")
    return None
