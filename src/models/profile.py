from dataclasses import asdict, dataclass

# Browser engines a profile can run on. A profile keeps its engine for life:
# the two keep incompatible browser data in the same directory.
ENGINES = ("camoufox", "chrome")


@dataclass
class Profile:
    name: str
    proxy: str | None = None
    os_type: str = "windows"
    # None = follow the proxy's exit IP (Camoufox geoip); set to pin a value.
    timezone: str | None = None
    locale: str | None = None
    engine: str = "camoufox"
    # Live view of the browser over noVNC (remote / Docker deployments).
    novnc: bool = False
    # Solve CAPTCHAs in the page through the captcha addon.
    captcha: bool = False

    def to_dict(self) -> dict:
        return asdict(self)
