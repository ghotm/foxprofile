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
    # 开启后浏览器以 Camoufox 的 forceScopeAccess 启动，供挑战点击读取
    # closed shadow root；默认关闭，修改后需要重启 profile 才会生效。
    click_stealth: bool = False

    def to_dict(self) -> dict:
        return asdict(self)
