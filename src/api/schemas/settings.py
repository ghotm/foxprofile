from pydantic import BaseModel, Field


class SettingsResponse(BaseModel):
    idle_release_minutes: int


class SettingsUpdate(BaseModel):
    idle_release_minutes: int = Field(
        ge=0,
        le=1440,
        description="Minutes without a client before a profile is stopped; 0 disables.",
    )
