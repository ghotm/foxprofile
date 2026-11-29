from typing import Literal

from pydantic import BaseModel, Field


class NavigateRequest(BaseModel):
    url: str
    wait_until: Literal["load", "domcontentloaded", "networkidle", "commit"] = "load"
    handle_challenge: bool = Field(
        False,
        description=(
            "Wait out a detected bot challenge (Cloudflare and friends) before returning; "
            "adds a `challenge` key with its type and resolution"
        ),
    )


class ClickRequest(BaseModel):
    selector: str = Field(
        description="Playwright selector: CSS, text=..., or role=button[name='...']"
    )
    timeout: int = Field(10_000, ge=100, le=120_000)


class TypeRequest(BaseModel):
    selector: str
    text: str = Field(max_length=20_000)
    submit: bool = Field(False, description="Press Enter after typing")
    clear: bool = Field(True, description="Replace the field's value instead of appending")
    timeout: int = Field(10_000, ge=100, le=120_000)


class PressRequest(BaseModel):
    key: str = Field(description="Key name such as Enter, Tab, Escape, Control+A")
    selector: str | None = None


class ClickAtRequest(BaseModel):
    x: float = Field(ge=0, description="Viewport X in CSS pixels, as on a screenshot")
    y: float = Field(ge=0, description="Viewport Y in CSS pixels, as on a screenshot")


class ScrollRequest(BaseModel):
    dx: int = Field(0, ge=-20000, le=20000)
    dy: int = Field(0, ge=-20000, le=20000)
    x: int | None = Field(None, ge=0, le=20000)
    y: int | None = Field(None, ge=0, le=20000)


class KeyboardTypeRequest(BaseModel):
    text: str = Field(max_length=20_000)


class WaitRequest(BaseModel):
    selector: str
    timeout: int = Field(15_000, ge=100, le=120_000)


class EvaluateRequest(BaseModel):
    script: str = Field(
        max_length=200_000,
        description="JavaScript expression or function body, e.g. document.title",
    )


class TabNewRequest(BaseModel):
    url: str | None = None


CaptchaKind = Literal["turnstile", "interstitial", "recaptcha_v2", "recaptcha_v3", "cutcaptcha"]


class CaptchaDetectResponse(BaseModel):
    type: CaptchaKind | None


class CaptchaSolveRequest(BaseModel):
    kind: CaptchaKind


class CaptchaSolveResponse(BaseModel):
    solved: bool
    type: CaptchaKind
