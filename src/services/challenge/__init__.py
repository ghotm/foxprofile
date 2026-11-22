"""挑战检测与等待层（移植自 trawl 的 ``packages/tiers``）。

这一层只有两类东西：**纯函数**和**轮询等待器**。前者从 HTML、响应头与状态码
判定页面属于 16 类挑战中的哪一类（``ChallengeType``），后者用 ``Budget`` 计量
时间、按厂商轮询页面是否已经通过。等待器只依赖 ``page`` 上少数几个方法
（``waiters.base.WaitPage`` 描述的协议），不 import ``playwright``，也不依赖
runner——浏览器对象由调用方传入。

本批只含检测、时间预算、cookie 快照与 7 个等待器，**不含点击求解与 PoW**：
Cloudflare 的 shadow DOM/坐标点击、ALTCHA/Friendly/CAP 的页面内 solver、
GeeTest/Shumei 的多模态求解都在后续批次（M3–M5），接线到 REST/MCP 同样在
后续批次。因此本包目前对用户不可见，也不改变任何现有 API 行为。
"""

from __future__ import annotations

from .anubis import (
    anubis_challenge_params,
    anubis_digest_input,
    anubis_page_state,
    is_anubis_page,
)
from .browser_wall import (
    Wall,
    has_anubis_destination_content,
    has_challenge_wall_markers,
    is_anubis_verification_url,
    is_blocked,
    is_challenge_wall,
    persistent_browser_wall,
)
from .budget import Budget
from .cookies import CookieContext, CookiePage, domain_matches, snapshot_cookies
from .detect import (
    detect_challenge_type,
    get_aws_waf_action,
    get_datadome_action,
    has_akamai_challenge,
    has_altcha,
    has_anubis_challenge,
    has_aws_waf_captcha,
    has_aws_waf_challenge,
    has_cap_challenge,
    has_cloudflare_challenge_header,
    has_data_dome_captcha,
    has_data_dome_challenge,
    has_ddos_guard_challenge,
    has_duckduckgo_challenge,
    has_embedded_widget_markers,
    has_friendly_captcha,
    has_hcaptcha,
    has_imperva_challenge,
    has_recaptcha,
    has_shumei,
    has_turnstile,
    is_cloudflare_challenge_title,
    is_cloudflare_error_url,
    is_cloudflare_page,
)
from .html_dom import Doc, parse_html
from .types import CHALLENGE_TYPES, ChallengeOutcome, ChallengeType, Resolution
from .waiters import (
    wait_akamai,
    wait_anubis,
    wait_awswaf,
    wait_cloudflare,
    wait_datadome,
    wait_ddosguard,
    wait_imperva,
    wait_visible,
)

# 扁平导出，按来源模块分组。同名冲突的 ``has_challenge_wall_markers`` 采用
# ``browser_wall`` 的版本（``is_challenge_wall`` 使用的就是它）；``detect`` 里
# 那份同名的底层实现仍可从 ``src.services.challenge.detect`` 取用。
__all__ = [
    # types
    "CHALLENGE_TYPES",
    "ChallengeType",
    "Resolution",
    "ChallengeOutcome",
    # budget
    "Budget",
    # html_dom
    "Doc",
    "parse_html",
    # anubis
    "is_anubis_page",
    "anubis_challenge_params",
    "anubis_digest_input",
    "anubis_page_state",
    # detect
    "detect_challenge_type",
    "is_cloudflare_error_url",
    "is_cloudflare_challenge_title",
    "has_cloudflare_challenge_header",
    "is_cloudflare_page",
    "has_turnstile",
    "get_aws_waf_action",
    "has_aws_waf_challenge",
    "has_aws_waf_captcha",
    "get_datadome_action",
    "has_data_dome_challenge",
    "has_data_dome_captcha",
    "has_ddos_guard_challenge",
    "has_duckduckgo_challenge",
    "has_anubis_challenge",
    "has_altcha",
    "has_friendly_captcha",
    "has_cap_challenge",
    "has_hcaptcha",
    "has_recaptcha",
    "has_shumei",
    "has_imperva_challenge",
    "has_akamai_challenge",
    "has_embedded_widget_markers",
    # browser_wall
    "Wall",
    "persistent_browser_wall",
    "is_blocked",
    "is_challenge_wall",
    "has_challenge_wall_markers",
    "is_anubis_verification_url",
    "has_anubis_destination_content",
    # cookies
    "domain_matches",
    "snapshot_cookies",
    "CookieContext",
    "CookiePage",
    # waiters
    "wait_cloudflare",
    "wait_imperva",
    "wait_akamai",
    "wait_ddosguard",
    "wait_awswaf",
    "wait_datadome",
    "wait_anubis",
    "wait_visible",
]
