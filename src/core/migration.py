"""Migrate on-disk data and clean up stale startup state.

The container keeps ``/data`` across image rebuilds, so the files written by an
older FoxProfile must keep working. Two small JSON files sit next to
``profiles.json``:

* ``schema_version.json`` — ``{"version": 2}``. Separate from ``profiles.json``
  because that file is a flat ``{name: profile}`` map; a version key inside it
  would be loaded as a profile called ``schema_version``.
* ``runtime.json`` — the runtime that last opened the data (Python, Camoufox and
  Playwright versions). When a new image changes one of them, the profiles are
  backed up once, a ``runtime-mismatch`` marker is written next to it, and the
  server refuses to start instead of touching user data. The marker keeps a
  restarting container from making a fresh copy on every attempt.

Nothing here deletes a profile directory. The only destructive work is the
startup cleanup of stale Xvfb/helper records in the temp directory, which is
limited to records whose runner process is already gone.
"""

from __future__ import annotations

import contextlib
import importlib.metadata
import json
import os
import pathlib
import shutil
import sys
import tempfile
from datetime import datetime
from typing import Any

from .config import SCHEMA_VERSION
from .logging import get_logger

logger = get_logger("core.migration")


class MigrationError(RuntimeError):
    """On-disk data could not be prepared; the message is safe to show the user."""


class SchemaTooNewError(MigrationError):
    """profiles.json was written by a newer FoxProfile than this build."""


# Fields added by schema 2. Only a missing key is filled in; a value already in
# the file (True/False/null) is the user's and is left exactly as it is.
PROFILE_FLAG_DEFAULTS: dict[str, bool] = {"novnc": False, "captcha": False}

VERSION_FILE_NAME = "schema_version.json"
RUNTIME_FILE_NAME = "runtime.json"
BACKUP_DIR_NAME = "backups"

# Written next to ``runtime.json`` before an incompatible start backs the
# profiles up. The container restarts on its own (``restart: unless-stopped``),
# so without it every restart would copy the whole data directory again until
# the volume fills up.
RUNTIME_MISMATCH_FILE_NAME = "runtime-mismatch"

# Left behind by a gatekeeper build that recorded its bound port. This one does
# not write such a file any more, so the cleanup is a no-op unless an old
# container left one in its temp directory.
_GATEKEEPER_FILE_GLOB = "foxprofile-gatekeeper*"


# -- JSON helpers -----------------------------------------------------------


def _write_json(path: pathlib.Path, value: Any) -> None:
    """Write ``value`` atomically: a sibling temp file, then os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(value, indent=4), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def _write_migration_json(path: pathlib.Path, value: Any) -> None:
    """_write_json with a readable error for an unwritable data directory."""
    try:
        _write_json(path, value)
    except OSError as e:
        raise MigrationError(
            f"Cannot write {path}: {e}. The data directory is not writable; check the "
            "mounted volume's permissions (PUID/PGID) and whether the original "
            "profiles.json was preserved."
        ) from e


def read_schema_version(path: str | pathlib.Path) -> int:
    """The recorded schema version, or 1 when the file is missing or unusable."""
    try:
        data = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return 1
    if not isinstance(data, dict):
        return 1
    value = data.get("version")
    # bool is an int subclass; True must not read as version 1.
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return 1
    return value


def _default_version_file(profiles_file: pathlib.Path) -> pathlib.Path:
    return profiles_file.with_name(VERSION_FILE_NAME)


# -- profiles.json migration ------------------------------------------------


def migrate_profiles_file(
    profiles_file: str | pathlib.Path,
    version_file: str | pathlib.Path | None = None,
) -> bool:
    """Fill in flags added by a newer schema, without touching anything else.

    Returns True when a file was written, False when the data was already
    current (or could not be read safely). A corrupt ``profiles.json`` is
    reported and left byte-for-byte untouched: the profile manager already
    refuses to load it, and rewriting it would destroy the user's last copy.
    """
    profiles_path = pathlib.Path(profiles_file)
    version_path = (
        pathlib.Path(version_file)
        if version_file is not None
        else _default_version_file(profiles_path)
    )

    recorded = read_schema_version(version_path)
    if recorded > SCHEMA_VERSION:
        raise SchemaTooNewError(
            f"{profiles_path} was written by schema {recorded}, but this build only "
            f"understands schema {SCHEMA_VERSION}. The data was written by a newer "
            "FoxProfile; upgrade the image or restore a backup. The files were left "
            "untouched."
        )

    try:
        raw = profiles_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        # Fresh install: there is nothing to migrate, only a version to record.
        if recorded != SCHEMA_VERSION:
            _write_migration_json(version_path, {"version": SCHEMA_VERSION})
            logger.info("Recorded schema version %s for the new data directory", SCHEMA_VERSION)
            return True
        return False
    except OSError as e:
        logger.error("Cannot read %s: %s", profiles_path, e)
        return False

    try:
        data = json.loads(raw)
    except (ValueError, TypeError) as e:
        logger.error("Cannot migrate %s: invalid JSON (%s); leaving it untouched", profiles_path, e)
        return False
    if not isinstance(data, dict):
        logger.error(
            "Cannot migrate %s: expected an object mapping profile names to profiles",
            profiles_path,
        )
        return False

    changed = False
    for name, entry in data.items():
        if not isinstance(entry, dict):
            logger.warning("Cannot migrate profile %r: its entry is not an object", name)
            continue
        for field, default in PROFILE_FLAG_DEFAULTS.items():
            if field not in entry:
                entry[field] = default
                changed = True

    wrote = False
    if changed:
        _write_migration_json(profiles_path, data)
        wrote = True
        logger.info("Migrated profiles.json to schema %s", SCHEMA_VERSION)
    if recorded != SCHEMA_VERSION:
        _write_migration_json(version_path, {"version": SCHEMA_VERSION})
        wrote = True
        logger.info("Recorded schema version %s", SCHEMA_VERSION)
    return wrote


# -- runtime compatibility --------------------------------------------------


def _package_version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return "unavailable"


def _chrome_engine_version() -> str:
    try:
        from chrome_engine.release import DEFAULT_VERSION
    except Exception:  # a missing engine must not stop the server from starting
        return "unavailable"
    return DEFAULT_VERSION


def current_runtime() -> dict[str, Any]:
    """The versions whose change makes existing profile directories suspect.

    ``schema_version`` is deliberately absent: it is handled by the idempotent
    profiles migration above, which must not turn into a backup-and-refuse loop
    of its own.
    """
    return {
        "python": f"{sys.version_info.major}.{sys.version_info.minor}",
        "camoufox": _package_version("camoufox"),
        "playwright": _package_version("playwright"),
        "chrome_engine": _chrome_engine_version(),
    }


def check_runtime(
    runtime_file: str | pathlib.Path,
    current: dict[str, Any],
) -> str | None:
    """Compare the record with ``current``; return a reason when incompatible.

    A missing or unreadable record counts as a first run: it is written and the
    server starts. New keys in ``current`` are merged into an older record. A
    changed value, or a key the running build no longer knows (a downgrade),
    returns a human-readable reason and leaves the record as it was.
    """
    path = pathlib.Path(runtime_file)
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        _write_json(path, current)
        return None
    except (OSError, ValueError, TypeError) as e:
        logger.warning("Ignoring unreadable runtime record %s: %s", path, e)
        _write_json(path, current)
        return None
    if not isinstance(stored, dict):
        logger.warning("Ignoring malformed runtime record %s", path)
        _write_json(path, current)
        return None

    differences = []
    for key, old in stored.items():
        if key not in current:
            differences.append(f"{key}: recorded {old!r}, not present in this build")
        elif current[key] != old:
            differences.append(f"{key}: recorded {old!r}, running {current[key]!r}")
    if differences:
        return "runtime changed since this data directory was last used: " + "; ".join(differences)

    if stored != current:
        # Only new keys are missing; keep the record useful for the next start.
        _write_json(path, current)
    return None


def backup_profile_dirs(
    data_dir: str | pathlib.Path,
    backup_dir: str | pathlib.Path,
    stamp: str,
) -> pathlib.Path:
    """Copy every profile directory into ``backup_dir/<data dir name>-<stamp>``.

    ``profiles.json`` sits next to the profile directories, not inside them, so
    it is copied too: without its names, proxies and switches a rollback would
    have the browser data but no registry pointing at it.
    """
    source = pathlib.Path(data_dir)
    destination = pathlib.Path(backup_dir) / f"{source.name}-{stamp}"
    source_resolved = source.resolve()
    if destination.resolve() == source_resolved or source_resolved in destination.resolve().parents:
        raise ValueError("the backup directory must not be inside the data directory")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not source.exists():
        destination.mkdir(parents=True, exist_ok=True)
    else:
        shutil.copytree(source, destination, symlinks=True, dirs_exist_ok=True)
        logger.warning("Backed up %s to %s", source, destination)
    registry = source.parent / "profiles.json"
    if registry.is_file():
        shutil.copy2(registry, destination / registry.name)
        logger.warning("Backed up %s to %s", registry, destination)
    return destination


def check_runtime_and_backup(
    runtime_file: str | pathlib.Path,
    current: dict[str, Any],
    *,
    data_dir: str | pathlib.Path,
    backup_dir: str | pathlib.Path,
    stamp: str | None = None,
) -> str | None:
    """Check the runtime; when it changed, back the profiles up once and return why.

    The caller is expected to refuse to start on a non-None result. The backup
    is made before the error reaches the user, and no profile directory is
    removed or recreated. A marker file records that the backup was already
    taken, so a supervisor that restarts the container does not copy the whole
    data directory again on every attempt. A compatible start removes the
    marker.
    """
    reason = check_runtime(runtime_file, current)
    marker = pathlib.Path(runtime_file).with_name(RUNTIME_MISMATCH_FILE_NAME)
    if reason is None:
        with contextlib.suppress(OSError):
            marker.unlink()
        return None
    if marker.exists():
        message = (
            f"{reason}. The profiles were already backed up to {backup_dir} by an earlier "
            f"start; refusing to start without copying them again. Review the backup, then "
            f"delete {marker} to allow a fresh one."
        )
        logger.error("%s", message)
        return message
    # Write the marker first: a crash in the middle of the copy must not lead to
    # another full copy on the next restart.
    try:
        _write_json(marker, {"reason": reason, "profile_backup_dir": str(backup_dir)})
    except OSError as e:
        message = (
            f"{reason}. Cannot write {marker} ({e}), so the profiles were not backed up. "
            f"Refusing to start."
        )
        logger.error("%s", message)
        return message
    stamp = stamp or datetime.now().strftime("%Y%m%d-%H%M%S")
    try:
        destination = backup_profile_dirs(data_dir, backup_dir, stamp)
    except (OSError, ValueError) as e:
        message = (
            f"{reason}. Backing the profiles up to {backup_dir} failed: {e}. Refusing to start. "
            f"Fix the problem, then delete {marker} to retry the backup."
        )
        logger.error("%s", message)
        return message
    message = (
        f"{reason}. The profiles were backed up to {destination}; "
        f"delete {runtime_file} only after reviewing that backup."
    )
    logger.error("Refusing to start: %s", message)
    return message


# -- startup cleanup --------------------------------------------------------


def _proc_stat(pid: int) -> tuple[str, int] | None:
    """(state, start time in clock ticks after boot) of a process, if any."""
    try:
        data = pathlib.Path(f"/proc/{pid}/stat").read_text()
        # comm (field 2) is in parentheses and may contain spaces or ")".
        fields = data[data.rindex(")") + 2 :].split()
        return fields[0], int(fields[19])
    except (OSError, ValueError, IndexError):
        return None


def _pid_alive(pid: int, start: int | None = None) -> bool:
    info = _proc_stat(pid)
    if info is None or info[0] == "Z":
        return False
    return start is None or info[1] == start


def _owned_by_us(path: pathlib.Path) -> bool:
    if os.name != "posix":
        return False
    try:
        return path.stat().st_uid == os.getuid()
    except OSError:
        return False


def _record_runner_alive(path: pathlib.Path) -> bool:
    """Whether the record's runner process still runs (a malformed record is stale)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        pid, start = (int(value) for value in data["runner"])
    except (OSError, ValueError, TypeError, KeyError):
        return False
    return _pid_alive(pid, start)


def _cleanup_records(root: pathlib.Path) -> int:
    removed = 0
    for run_dir in root.glob("foxprofile-*"):
        # Only the private per-UID record directory (display.py). Profile data
        # directories in tests are also called foxprofile-*, and their JSON
        # files are user data, not records.
        suffix = run_dir.name.removeprefix("foxprofile-")
        if not suffix.isdigit() or not run_dir.is_dir() or not _owned_by_us(run_dir):
            continue
        for path in run_dir.iterdir():
            if path.is_dir():
                continue
            if path.name.startswith(".") and path.name.endswith(".tmp"):
                try:
                    pid = int(path.name[1:-4])
                except ValueError:
                    continue
                stale = not _pid_alive(pid)
            elif path.suffix == ".json":
                stale = not _record_runner_alive(path)
            else:
                # Not ours; a private record dir can still hold a user's file.
                continue
            if not stale:
                continue
            with contextlib.suppress(OSError):
                path.unlink()
                removed += 1
    return removed


def _cleanup_x_locks(root: pathlib.Path) -> int:
    """Remove X locks whose owning process is gone, plus their sockets."""
    removed = 0
    sockets = root / ".X11-unix"
    for lock in root.glob(".X*-lock"):
        name = lock.name
        if not lock.is_file() or not name.startswith(".X") or not name.endswith("-lock"):
            continue
        display = name[2:-5]
        if not display.isdigit():
            continue
        try:
            owner = int(lock.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            # Cannot prove it is stale; a live Xvfb would remove its own lock.
            continue
        if _pid_alive(owner):
            continue
        for leftover in (lock, sockets / f"X{display}"):
            with contextlib.suppress(OSError):
                if leftover.exists():
                    leftover.unlink()
                    removed += 1
    return removed


def _cleanup_gatekeeper_files(root: pathlib.Path) -> int:
    removed = 0
    for path in root.glob(_GATEKEEPER_FILE_GLOB):
        if not path.is_file():
            continue
        with contextlib.suppress(OSError):
            path.unlink()
            removed += 1
    return removed


def cleanup_stale(tmp_root: str | pathlib.Path | None = None) -> int:
    """Stop stale Xvfbs and remove the temp files they and old runs left.

    ``tmp_root`` exists for tests. With the real temp directory this first asks
    the display module to stop recorded Xvfbs of runners that are gone (it pins
    processes by PID and start time), then removes leftover records, X locks
    with a dead owner and old gatekeeper port files. Returns the number of
    files removed by the file pass.
    """
    if os.name != "posix":
        return 0
    root = pathlib.Path(tmp_root) if tmp_root is not None else pathlib.Path(tempfile.gettempdir())
    if tmp_root is None:
        from ..services.browser import display

        display.sweep_stale()
    removed = _cleanup_records(root) + _cleanup_x_locks(root)
    removed += _cleanup_gatekeeper_files(root)
    if removed:
        logger.info("Removed %d stale runtime file(s) from %s", removed, root)
    return removed
