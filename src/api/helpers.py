"""Shared helpers for API routes (DRY)."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from fastapi import HTTPException

from ..core.config import DATA_DIR
from .schemas.profiles import ProfileResponse

if TYPE_CHECKING:
    from ..interfaces import IBrowserLauncher, IProfileManager
    from ..models.profile import Profile


def require_profile(name: str, pm: IProfileManager) -> Profile:
    """The profile, or 404. Use the returned object rather than indexing
    pm.profiles again: a concurrent delete can remove it in between."""
    profile = pm.profiles.get(name)
    if profile is None:
        raise HTTPException(status_code=404, detail=f"Profile '{name}' not found")
    return profile


def require_camoufox_engine(name: str, pm: IProfileManager, feature: str) -> None:
    """Refuse *feature* for a non-Camoufox profile: 404 when it does not exist,
    400 when the engine cannot provide it."""
    profile = require_profile(name, pm)
    if profile.engine != "camoufox":
        raise HTTPException(
            status_code=400,
            detail=f"engine_not_supported: {feature} requires a camoufox profile",
        )


def build_profile_response(
    name: str,
    pm: IProfileManager,
    bl: IBrowserLauncher,
) -> ProfileResponse:
    """Build a ProfileResponse DTO for the given profile name."""
    return profile_response(require_profile(name, pm), bl)


def profile_response(profile: Profile, bl: IBrowserLauncher) -> ProfileResponse:
    return ProfileResponse(
        name=profile.name,
        proxy=profile.proxy,
        os_type=profile.os_type,
        timezone=profile.timezone,
        locale=profile.locale,
        engine=profile.engine,
        novnc=profile.novnc,
        captcha=profile.captcha,
        click_stealth=profile.click_stealth,
        data_dir=os.path.join(os.getcwd(), DATA_DIR, profile.name),
        is_running=bl.is_running(profile.name),
    )
