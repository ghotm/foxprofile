"""types: the shared vocabulary every later challenge module imports."""

from dataclasses import FrozenInstanceError
from typing import get_args

import pytest

from src.services.challenge.types import (
    CHALLENGE_TYPES,
    ChallengeOutcome,
    ChallengeType,
    Resolution,
)

EXPECTED_TYPES = (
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


def test_challenge_types_keeps_the_source_order():
    assert CHALLENGE_TYPES == EXPECTED_TYPES
    assert len(CHALLENGE_TYPES) == 16


def test_literal_matches_the_tuple():
    assert get_args(ChallengeType) == CHALLENGE_TYPES


def test_resolution_values():
    assert set(get_args(Resolution)) == {
        "ok",
        "timeout",
        "blocked",
        "captcha-required",
        "ip-blocked",
    }


def test_outcome_defaults_and_frozenness():
    outcome = ChallengeOutcome(type="none", resolution="ok")
    assert outcome.solved == ()
    assert outcome.reason == ""
    assert outcome == ChallengeOutcome(type="none", resolution="ok")
    with pytest.raises(FrozenInstanceError):
        outcome.reason = "changed"
