"""Server-wide settings; a change applies to every running profile."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from ..dependencies import get_settings
from ..schemas.settings import SettingsResponse, SettingsUpdate

router = APIRouter(prefix="/settings", tags=["settings"])


@router.get("", response_model=SettingsResponse)
def read_settings(settings=Depends(get_settings)) -> SettingsResponse:
    return SettingsResponse(idle_release_minutes=settings.idle_release_minutes)


@router.patch("", response_model=SettingsResponse)
def update_settings(body: SettingsUpdate, settings=Depends(get_settings)) -> SettingsResponse:
    """Persist the new timeout; the idle reaper reads it on its next sweep."""
    settings.set_idle_release_minutes(body.idle_release_minutes)
    return SettingsResponse(idle_release_minutes=settings.idle_release_minutes)
