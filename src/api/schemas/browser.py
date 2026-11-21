from pydantic import BaseModel


class BrowserStatusResponse(BaseModel):
    name: str
    is_running: bool


class RunningBrowsersResponse(BaseModel):
    running: list[str]
    count: int


class LaunchResponse(BaseModel):
    success: bool
    message: str


class WsEndpointResponse(BaseModel):
    name: str
    url: str
    locked: bool


class WsLockResponse(BaseModel):
    name: str
    locked: bool
