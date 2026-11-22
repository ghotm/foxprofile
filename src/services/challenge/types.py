"""挑战（challenge）词汇表：墙属于哪种类型，以及它最终如何了结。

元组的顺序就是源项目记录的检测顺序；后续模块会遍历它，因此顺序属于契约，
而非实现细节。``ChallengeType`` 以 ``Literal`` 重复同样的 16 个取值，因为
``Literal`` 无法由运行期元组构造。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

ChallengeType = Literal[
    "cloudflare-interstitial",
    "cloudflare-turnstile",
    "hcaptcha",
    "recaptcha",
    "cap",
    "imperva",
    "akamai",
    "ddos-guard",
    "aws-waf",
    "datadome",
    "duckduckgo",
    "anubis",
    "altcha",
    "friendly-captcha",
    "shumei",
    "none",
]

CHALLENGE_TYPES: tuple[ChallengeType, ...] = (
    "cloudflare-interstitial",
    "cloudflare-turnstile",
    "hcaptcha",
    "recaptcha",
    "cap",
    "imperva",
    "akamai",
    "ddos-guard",
    "aws-waf",
    "datadome",
    "duckduckgo",
    "anubis",
    "altcha",
    "friendly-captcha",
    "shumei",
    "none",
)

# 源项目里所有 waiter 的 resolution 类型的并集。
Resolution = Literal["ok", "timeout", "blocked", "captcha-required", "ip-blocked"]


@dataclass(frozen=True)
class ChallengeOutcome:
    """router 最终确定的结果：墙的类型以及它是如何被解决的。

    ``solved`` 记录途中解掉的页面内嵌 captcha 名称（供诊断和调用方汇报）,
    ``reason`` 是留给日志的自由文本；两者都不参与路由决策。
    """

    type: ChallengeType
    resolution: Resolution
    solved: tuple[str, ...] = ()
    reason: str = ""
