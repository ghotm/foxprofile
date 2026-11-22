"""The challenge vocabulary: what kind a wall is and how it ended.

The tuple order is the detection order the source project documents; later
modules iterate it, so it is part of the contract, not an implementation
detail. ``ChallengeType`` repeats the same 16 values as a ``Literal`` because
``Literal`` cannot be built from a runtime tuple.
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

# The union of every waiter's resolution type in the source project.
Resolution = Literal["ok", "timeout", "blocked", "captcha-required", "ip-blocked"]


@dataclass(frozen=True)
class ChallengeOutcome:
    """What the router settled on: the wall's kind and how it was resolved.

    ``solved`` names the page-embedded captchas that were solved on the way
    (for diagnostics and for the caller's reporting), ``reason`` is free text
    for logs; neither takes part in routing decisions.
    """

    type: ChallengeType
    resolution: Resolution
    solved: tuple[str, ...] = ()
    reason: str = ""
