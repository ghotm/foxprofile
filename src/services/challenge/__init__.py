"""挑战检测、等待与求解层（移植自 trawl 的 ``packages/tiers``）。

这一层有**纯函数**、**轮询等待器**与**触发式求解器**三类东西。前者从 HTML、
响应头与状态码判定页面属于 16 类挑战中的哪一类（``ChallengeType``）；等待器用
``Budget`` 计量时间、按厂商轮询页面是否已经过去；求解器只驱动页面内 widget 的
JavaScript（Turnstile / ALTCHA / Friendly / CAP），不写回 DOM。两者都只依赖
``page`` 上少数几个方法，不 import ``playwright``，也不依赖 runner——浏览器对象
由调用方传入。

本批（M4）已有：检测、时间预算、cookie 快照、7 个等待器、Cloudflare 点击链、
Turnstile 独立 widget 等待器，以及 ALTCHA / Friendly / CAP 的求解器与本地 PoW
运行时（子进程 + 硬超时）。hCaptcha / reCAPTCHA / GeeTest / 数美、以及 2Captcha
profiles 仍在后续批次；接线到 REST/MCP 也不在本包内。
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
    has_challenge_wall_markers,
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
from .pow import prewarm
from .solvers import solve_altcha, solve_cap, solve_friendly
from .types import CHALLENGE_TYPES, ChallengeOutcome, ChallengeType, Resolution
from .waiters import (
    wait_akamai,
    wait_anubis,
    wait_awswaf,
    wait_cloudflare,
    wait_datadome,
    wait_ddosguard,
    wait_imperva,
    wait_turnstile_widget,
    wait_visible,
)

# 扁平导出，按来源模块分组。``has_challenge_wall_markers`` 只有一个实现
# （``detect`` 模块，对应 ``detect.ts:462``），``browser_wall`` 与 ``pow`` 侧的
# 调用方都从这里取，避免多份正则各自演化。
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
    "wait_turnstile_widget",
    # solvers
    "solve_altcha",
    "solve_friendly",
    "solve_cap",
    # pow
    "prewarm",
]
