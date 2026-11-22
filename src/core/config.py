import os

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass


def _env(key: str, default: str) -> str:
    """Read the FOXPROFILE_<key> environment variable."""
    return os.getenv(f"FOXPROFILE_{key}", default)


PROFILES_FILE = _env("PROFILES_FILE", "profiles.json")
# Settings changed at run time (idle release); separate from profiles.json.
SETTINGS_FILE = _env("SETTINGS_FILE", "settings.json")
DATA_DIR = _env("DATA_DIR", "camoufox_data")
LOG_DIR = _env("LOG_DIR", "logs")
LOG_LEVEL = _env("LOG_LEVEL", "INFO")
PROXY_CHECK_TIMEOUT = int(_env("PROXY_TIMEOUT", "10"))
LANGUAGE = _env("LANG", "en")

API_HOST = _env("API_HOST", "127.0.0.1")
API_PORT = int(_env("API_PORT", "8000"))

# Seconds the API waits for a launched browser to report ready or failed.
LAUNCH_WAIT_TIMEOUT = int(_env("LAUNCH_TIMEOUT", "90"))


def _int_env(key: str, default: int) -> int:
    try:
        return int(_env(key, str(default)))
    except ValueError:
        return default


# Initial idle-release timeout, in minutes; 0 disables it. settings.json wins
# once someone changes it from the panel or the API.
IDLE_RELEASE_MINUTES = _int_env("IDLE_RELEASE_MINUTES", 60)
if not 0 <= IDLE_RELEASE_MINUTES <= 1440:
    IDLE_RELEASE_MINUTES = 60

FINGERPRINT_FILE = "fingerprint.json"


def _headless(value: str) -> bool | str:
    """'true'/'false', or 'virtual' (Linux: hidden Xvfb display, more stealthy)."""
    value = value.strip().lower()
    if value == "virtual":
        return "virtual"
    return value in ("1", "true", "yes")


# Browsers open hidden when true; server mode turns this on by default.
HEADLESS = _headless(_env("HEADLESS", "false"))

# Reopen the tabs a profile had open when it was last stopped.
RESTORE_TABS = _env("RESTORE_TABS", "true").strip().lower() in ("1", "true", "yes")

# Shared secret for the REST API, the web panel and the MCP server. Required
# whenever the API listens on anything other than the loopback interface.
API_TOKEN = _env("API_TOKEN", "")

# Server mode: the API speaks to a remote browser service over a WebSocket
# instead of launching browsers in-process.
WS_MODE = _env("WS_MODE", "") == "1"
# Port the browser service listens on inside the container.
WS_PORT = int(_env("WS_PORT", "9300"))
# Public host name noVNC clients should connect to; empty means the request host.
PUBLIC_WS_HOST = _env("PUBLIC_WS_HOST", "")
NOVNC_RESOLUTION = _env("NOVNC_RESOLUTION", "1280x800x24")
TWOCAPTCHA_API_KEY = _env("TWOCAPTCHA_API_KEY", "")

# Bumped when the on-disk profile layout changes, so state can be migrated.
SCHEMA_VERSION = 2
