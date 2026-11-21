"""On-disk data migration, runtime compatibility and startup cleanup."""

import json
import os
from pathlib import Path

import pytest

from src.core.migration import (
    RUNTIME_MISMATCH_FILE_NAME,
    SCHEMA_VERSION,
    MigrationError,
    SchemaTooNewError,
    backup_profile_dirs,
    check_runtime,
    check_runtime_and_backup,
    cleanup_stale,
    migrate_profiles_file,
    read_schema_version,
)


def _write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value), encoding="utf-8")


def _profile(name: str = "alice", **extra) -> dict:
    data = {
        "name": name,
        "proxy": "1.2.3.4:8080",
        "os_type": "windows",
        "timezone": "Europe/Berlin",
        "locale": "de-DE",
        "engine": "camoufox",
        "unknown_future_field": {"keep": True},
    }
    data.update(extra)
    return data


def _proc_start(pid: int) -> int | None:
    try:
        data = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    fields = data[data.rindex(")") + 2 :].split()
    return int(fields[19])


def _dead_pid() -> int:
    for pid in range(999_999, 1, -1):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return pid
        except PermissionError:
            continue
    raise RuntimeError("no unused PID found")


# -- schema version ---------------------------------------------------------


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (None, 1),  # missing file
        ("not json", 1),
        ("[]", 1),
        ("{}", 1),
        ('{"version": "2"}', 1),
        ('{"version": true}', 1),  # bool is an int subclass; must not count
        ('{"version": -1}', 1),
        ('{"version": 2}', 2),
        ('{"version": 3}', 3),
    ],
)
def test_read_schema_version(tmp_path, content, expected):
    path = tmp_path / "schema_version.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    assert read_schema_version(path) == expected


# -- profiles migration -----------------------------------------------------


def test_migration_adds_flags_and_preserves_everything_else(tmp_path):
    profiles = tmp_path / "profiles.json"
    version = tmp_path / "schema_version.json"
    _write_json(profiles, {"alice": _profile()})

    assert migrate_profiles_file(profiles, version_file=version) is True

    data = json.loads(profiles.read_text(encoding="utf-8"))
    alice = data["alice"]
    assert alice["novnc"] is False
    assert alice["captcha"] is False
    # Nothing else may be rewritten or dropped.
    expected = _profile()
    assert {k: v for k, v in alice.items() if k not in ("novnc", "captcha")} == expected
    assert read_schema_version(version) == 2
    assert json.loads(version.read_text(encoding="utf-8")) == {"version": 2}


def test_migration_does_not_add_version_into_profiles_file(tmp_path):
    """R49: profiles.json is {name: profile}; a version key would become a profile."""
    profiles = tmp_path / "profiles.json"
    _write_json(profiles, {"alice": _profile()})

    migrate_profiles_file(profiles)

    data = json.loads(profiles.read_text(encoding="utf-8"))
    assert set(data) == {"alice"}
    assert "schema_version" not in data
    assert read_schema_version(tmp_path / "schema_version.json") == 2


def test_migration_is_idempotent(tmp_path):
    profiles = tmp_path / "profiles.json"
    version = tmp_path / "schema_version.json"
    _write_json(profiles, {"alice": _profile()})

    assert migrate_profiles_file(profiles, version_file=version) is True
    content = profiles.read_bytes()
    profiles_mtime = profiles.stat().st_mtime_ns
    version_mtime = version.stat().st_mtime_ns

    assert migrate_profiles_file(profiles, version_file=version) is False

    assert profiles.read_bytes() == content
    assert profiles.stat().st_mtime_ns == profiles_mtime
    assert version.stat().st_mtime_ns == version_mtime


def test_migration_keeps_existing_flag_values(tmp_path):
    profiles = tmp_path / "profiles.json"
    version = tmp_path / "schema_version.json"
    _write_json(profiles, {"alice": _profile(novnc=True, captcha=False)})

    migrate_profiles_file(profiles, version_file=version)

    alice = json.loads(profiles.read_text(encoding="utf-8"))["alice"]
    assert alice["novnc"] is True
    assert alice["captcha"] is False


def test_migration_skips_a_corrupt_file_without_raising(tmp_path):
    profiles = tmp_path / "profiles.json"
    version = tmp_path / "schema_version.json"
    profiles.write_text("{ this is not json", encoding="utf-8")

    assert migrate_profiles_file(profiles, version_file=version) is False

    # The user's bytes are left untouched; no version pretends the file is fine.
    assert profiles.read_text(encoding="utf-8") == "{ this is not json"
    assert not version.exists()
    assert read_schema_version(version) == 1


def test_migration_skips_non_mapping_json(tmp_path):
    profiles = tmp_path / "profiles.json"
    version = tmp_path / "schema_version.json"
    _write_json(profiles, ["not", "a", "profile", "map"])

    assert migrate_profiles_file(profiles, version_file=version) is False
    assert json.loads(profiles.read_text(encoding="utf-8")) == ["not", "a", "profile", "map"]
    assert not version.exists()


def test_migration_on_missing_profiles_file_only_records_version(tmp_path):
    profiles = tmp_path / "profiles.json"
    version = tmp_path / "schema_version.json"

    assert migrate_profiles_file(profiles, version_file=version) is True
    assert not profiles.exists()
    assert read_schema_version(version) == 2
    assert migrate_profiles_file(profiles, version_file=version) is False


def test_migration_from_version_1_writes_version_2(tmp_path):
    profiles = tmp_path / "profiles.json"
    version = tmp_path / "schema_version.json"
    _write_json(profiles, {"alice": _profile()})
    _write_json(version, {"version": 1})

    assert migrate_profiles_file(profiles, version_file=version) is True

    assert read_schema_version(version) == 2
    assert json.loads(version.read_text(encoding="utf-8")) == {"version": 2}
    alice = json.loads(profiles.read_text(encoding="utf-8"))["alice"]
    assert alice["novnc"] is False and alice["captcha"] is False


def test_migration_refuses_a_file_from_a_newer_schema(tmp_path):
    profiles = tmp_path / "profiles.json"
    version = tmp_path / "schema_version.json"
    _write_json(profiles, {"alice": _profile()})
    _write_json(version, {"version": SCHEMA_VERSION + 1})
    original = profiles.read_bytes()

    with pytest.raises(SchemaTooNewError) as exc:
        migrate_profiles_file(profiles, version_file=version)

    message = str(exc.value)
    assert "newer" in message
    assert "upgrade" in message
    # The future version's file must not be touched or downgraded.
    assert profiles.read_bytes() == original
    assert read_schema_version(version) == SCHEMA_VERSION + 1


def test_migration_write_failure_is_a_readable_migration_error(tmp_path, monkeypatch):
    import src.core.migration as migration_mod

    profiles = tmp_path / "profiles.json"
    version = tmp_path / "schema_version.json"
    _write_json(profiles, {"alice": _profile()})

    def unreadable(path, value):
        raise OSError("Read-only file system")

    monkeypatch.setattr(migration_mod, "_write_json", unreadable)

    with pytest.raises(MigrationError) as exc:
        migrate_profiles_file(profiles, version_file=version)

    assert not isinstance(exc.value, OSError)
    message = str(exc.value)
    assert "not writable" in message
    assert "PUID/PGID" in message
    assert "preserved" in message


# -- runtime record ---------------------------------------------------------


def test_first_run_writes_runtime_record_and_is_compatible(tmp_path):
    runtime = tmp_path / "runtime.json"
    current = {"schema_version": 2, "camoufox": "0.5.9", "python": "3.12"}

    assert check_runtime(runtime, current) is None
    assert json.loads(runtime.read_text(encoding="utf-8")) == current


def test_same_runtime_is_compatible(tmp_path):
    runtime = tmp_path / "runtime.json"
    current = {"schema_version": 2, "camoufox": "0.5.9"}
    _write_json(runtime, current)

    assert check_runtime(runtime, current) is None


def test_new_record_fields_are_merged_without_backup(tmp_path):
    runtime = tmp_path / "runtime.json"
    _write_json(runtime, {"schema_version": 2, "camoufox": "0.5.9"})
    current = {"schema_version": 2, "camoufox": "0.5.9", "python": "3.12"}

    assert check_runtime(runtime, current) is None
    assert json.loads(runtime.read_text(encoding="utf-8")) == current


def test_changed_runtime_reports_incompatibility_and_keeps_record(tmp_path):
    runtime = tmp_path / "runtime.json"
    stored = {"schema_version": 2, "camoufox": "0.5.7", "python": "3.12"}
    _write_json(runtime, stored)

    reason = check_runtime(runtime, {"schema_version": 2, "camoufox": "0.5.9", "python": "3.12"})

    assert reason is not None
    assert "camoufox" in reason
    assert json.loads(runtime.read_text(encoding="utf-8")) == stored


def test_removed_record_field_is_incompatible(tmp_path):
    runtime = tmp_path / "runtime.json"
    _write_json(runtime, {"schema_version": 2, "camoufox": "0.5.9", "retired": "x"})

    reason = check_runtime(runtime, {"schema_version": 2, "camoufox": "0.5.9"})

    assert reason is not None
    assert "retired" in reason


def test_corrupt_runtime_record_is_rewritten(tmp_path):
    runtime = tmp_path / "runtime.json"
    runtime.write_text("{broken", encoding="utf-8")
    current = {"schema_version": 2}

    assert check_runtime(runtime, current) is None
    assert json.loads(runtime.read_text(encoding="utf-8")) == current


# -- incompatible runtime triggers a backup --------------------------------


def test_incompatible_runtime_backs_up_profiles(tmp_path):
    data_dir = tmp_path / "camoufox_data"
    profile = data_dir / "alice"
    profile.mkdir(parents=True)
    (profile / "x.txt").write_text("data", encoding="utf-8")
    runtime = tmp_path / "runtime.json"
    _write_json(runtime, {"schema_version": 2, "camoufox": "0.5.7"})
    backups = tmp_path / "backups"

    reason = check_runtime_and_backup(
        runtime,
        {"schema_version": 2, "camoufox": "0.5.9"},
        data_dir=data_dir,
        backup_dir=backups,
        stamp="2026-11-21T00-00-00",
    )

    assert reason is not None
    backup = backups / "camoufox_data-2026-11-21T00-00-00"
    assert (backup / "alice" / "x.txt").read_text(encoding="utf-8") == "data"
    # Refusing to start must not rewrite the record that explains why.
    assert json.loads(runtime.read_text(encoding="utf-8"))["camoufox"] == "0.5.7"


def test_compatible_runtime_does_not_back_up(tmp_path):
    data_dir = tmp_path / "camoufox_data"
    data_dir.mkdir()
    runtime = tmp_path / "runtime.json"
    current = {"schema_version": 2, "camoufox": "0.5.9"}

    reason = check_runtime_and_backup(
        runtime,
        current,
        data_dir=data_dir,
        backup_dir=tmp_path / "backups",
    )

    assert reason is None
    assert not (tmp_path / "backups").exists()


def test_incompatible_runtime_backs_up_only_once_across_restarts(tmp_path):
    data_dir = tmp_path / "camoufox_data"
    (data_dir / "alice").mkdir(parents=True)
    (data_dir / "alice" / "x.txt").write_text("data", encoding="utf-8")
    runtime = tmp_path / "runtime.json"
    _write_json(runtime, {"schema_version": 2, "camoufox": "0.5.7"})
    backups = tmp_path / "backups"
    current = {"schema_version": 2, "camoufox": "0.5.9"}
    marker = tmp_path / RUNTIME_MISMATCH_FILE_NAME

    first = check_runtime_and_backup(
        runtime, current, data_dir=data_dir, backup_dir=backups, stamp="first"
    )

    assert first is not None
    assert marker.exists()
    assert (backups / "camoufox_data-first" / "alice" / "x.txt").is_file()

    # A composing supervisor restarts the container: the marker must stop a
    # second full copy, which would fill the volume on every loop.
    second = check_runtime_and_backup(
        runtime, current, data_dir=data_dir, backup_dir=backups, stamp="second"
    )

    assert second is not None
    assert "already backed up" in second
    assert sorted(p.name for p in backups.iterdir()) == ["camoufox_data-first"]


def test_compatible_runtime_clears_the_mismatch_marker(tmp_path):
    data_dir = tmp_path / "camoufox_data"
    data_dir.mkdir()
    runtime = tmp_path / "runtime.json"
    marker = tmp_path / RUNTIME_MISMATCH_FILE_NAME
    marker.write_text("{}", encoding="utf-8")

    reason = check_runtime_and_backup(
        runtime,
        {"schema_version": 2, "camoufox": "0.5.9"},
        data_dir=data_dir,
        backup_dir=tmp_path / "backups",
    )

    assert reason is None
    assert not marker.exists()


def test_backup_profile_dirs_copies_the_tree(tmp_path):
    profile = tmp_path / "camoufox_data" / "alice"
    profile.mkdir(parents=True)
    (profile / "x.txt").write_text("data", encoding="utf-8")

    dest = backup_profile_dirs(
        tmp_path / "camoufox_data", tmp_path / "backups", "2026-11-21T00-00-00"
    )

    assert dest == tmp_path / "backups" / "camoufox_data-2026-11-21T00-00-00"
    assert (dest / "alice" / "x.txt").read_text(encoding="utf-8") == "data"


def test_backup_includes_the_profiles_registry(tmp_path):
    data_dir = tmp_path / "data"
    profiles_dir = data_dir / "profiles"
    profile = profiles_dir / "alice"
    profile.mkdir(parents=True)
    (profile / "x.txt").write_text("data", encoding="utf-8")
    registry = data_dir / "profiles.json"
    _write_json(registry, {"alice": {"name": "alice", "proxy": "192.0.2.1:8080"}})

    dest = backup_profile_dirs(profiles_dir, tmp_path / "backups", "stamp")

    # The registry lives next to the profile directories, but a rollback needs
    # it: without it the browser data has no names/proxies/switches.
    assert json.loads((dest / "profiles.json").read_text(encoding="utf-8")) == {
        "alice": {"name": "alice", "proxy": "192.0.2.1:8080"}
    }
    assert (dest / "alice" / "x.txt").is_file()


def test_backup_without_a_registry_still_succeeds(tmp_path):
    profiles_dir = tmp_path / "data" / "profiles"
    (profiles_dir / "alice").mkdir(parents=True)

    dest = backup_profile_dirs(profiles_dir, tmp_path / "backups", "stamp")

    assert (dest / "alice").is_dir()
    assert not (dest / "profiles.json").exists()


def test_backup_refuses_to_copy_into_the_data_directory(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()

    with pytest.raises(ValueError):
        backup_profile_dirs(data_dir, data_dir / "backups", "2026-11-21T00-00-00")


# -- startup cleanup --------------------------------------------------------


@pytest.mark.skipif(os.name != "posix" or not Path("/proc").is_dir(), reason="needs /proc")
def test_cleanup_stale_removes_only_stale_files(tmp_path):
    root = tmp_path / "tmp"
    run_dir = root / f"foxprofile-{os.getuid()}"
    run_dir.mkdir(parents=True)
    sockets = root / ".X11-unix"
    sockets.mkdir()
    dead = _dead_pid()

    dead_record = run_dir / f"{dead}.json"
    _write_json(
        dead_record,
        {"runner": [dead, 1], "xvfb": [dead, 1], "display": 98, "extra": []},
    )
    live_record = run_dir / f"{os.getpid()}.json"
    _write_json(
        live_record,
        {
            "runner": [os.getpid(), _proc_start(os.getpid())],
            "xvfb": [dead, 1],
            "display": 97,
            "extra": [],
        },
    )
    stray_tmp = run_dir / f".{dead}.tmp"
    stray_tmp.write_text("{}", encoding="utf-8")
    notes = run_dir / "notes.txt"
    notes.write_text("unrelated", encoding="utf-8")

    dead_lock = root / ".X98-lock"
    dead_lock.write_text(str(dead), encoding="utf-8")
    dead_socket = sockets / "X98"
    dead_socket.write_text("", encoding="utf-8")
    live_lock = root / ".X97-lock"
    live_lock.write_text(str(os.getpid()), encoding="utf-8")
    live_socket = sockets / "X97"
    live_socket.write_text("", encoding="utf-8")

    gatekeeper = root / "foxprofile-gatekeeper.json"
    _write_json(gatekeeper, {"port": 9300})
    unrelated = root / "keep.txt"
    unrelated.write_text("keep", encoding="utf-8")
    # Integration-test profile data trees also start with "foxprofile-"; their
    # JSON files are user data and must never be treated as runner records.
    decoy = root / "foxprofile-itest-abc123"
    decoy.mkdir()
    decoy_file = decoy / "prefs.json"
    _write_json(decoy_file, {"keep": True})

    cleanup_stale(tmp_root=root)

    assert not dead_record.exists()
    assert live_record.exists()
    assert not stray_tmp.exists()
    assert notes.exists()
    assert not dead_lock.exists()
    assert not dead_socket.exists()
    assert live_lock.exists()
    assert live_socket.exists()
    assert not gatekeeper.exists()
    assert unrelated.exists()
    assert decoy_file.exists()


def test_cleanup_stale_without_gatekeeper_file_does_not_raise(tmp_path):
    assert cleanup_stale(tmp_root=tmp_path) == 0
