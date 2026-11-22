"""Settings changed from the panel or the REST API, stored next to the profiles.

Unlike ``config.py`` (environment variables read once at import time), these
values must change while the server runs, so they live in their own JSON file.
The environment variable is only the initial default: a value saved from the
panel wins, including ``0`` (a deliberate "off", not "unset").
"""

from __future__ import annotations

import contextlib
import json
import os
import pathlib
import threading

from . import config
from .logging import get_logger

logger = get_logger("core.settings")

IDLE_RELEASE_MIN = 0
IDLE_RELEASE_MAX = 1440


def _valid_idle(value: object) -> bool:
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and IDLE_RELEASE_MIN <= value <= IDLE_RELEASE_MAX
    )


class SettingsStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        # The env var is the initial value; load() replaces it when the file
        # already holds a choice.
        self._idle_release_minutes = config.IDLE_RELEASE_MINUTES
        self.load()

    @property
    def idle_release_minutes(self) -> int:
        with self._lock:
            return self._idle_release_minutes

    def set_idle_release_minutes(self, value: int) -> None:
        """Persist a new timeout; 0 disables the idle reaper."""
        if not _valid_idle(value):
            raise ValueError(
                f"idle_release_minutes must be an integer between "
                f"{IDLE_RELEASE_MIN} and {IDLE_RELEASE_MAX}"
            )
        with self._lock:
            self._idle_release_minutes = value
        self.save()

    def load(self) -> None:
        """Read the file, falling back to the env default when it is unusable."""
        value = config.IDLE_RELEASE_MINUTES
        path = pathlib.Path(config.SETTINGS_FILE)
        try:
            with path.open(encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            data = None
        except (OSError, ValueError) as e:
            logger.warning("Cannot read settings from %s: %s", path, e)
            data = None

        if isinstance(data, dict):
            candidate = data.get("idle_release_minutes")
            if _valid_idle(candidate):
                value = candidate
            elif candidate is not None:
                logger.warning(
                    "Ignoring out-of-range idle_release_minutes %r in %s", candidate, path
                )

        with self._lock:
            self._idle_release_minutes = value

    def save(self) -> None:
        """Atomic write: a temp file, then os.replace (same pattern as profiles)."""
        path = pathlib.Path(config.SETTINGS_FILE)
        tmp = path.with_suffix(".json.tmp")
        with self._lock:
            data = {"idle_release_minutes": self._idle_release_minutes}
        try:
            tmp.write_text(json.dumps(data, indent=4), encoding="utf-8")
            os.replace(tmp, path)
            logger.debug("Settings saved to %s", path)
        except Exception as e:
            logger.exception("Error saving settings: %s", e)
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)
