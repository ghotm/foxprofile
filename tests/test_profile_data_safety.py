"""profiles.json load/save safety: never replace a readable file with nothing."""

from __future__ import annotations

import json
import logging

import pytest

from src.services.profile.manager import ProfileDataError


@pytest.fixture()
def manager_module(tmp_path, monkeypatch):
    data_dir = str(tmp_path / "camoufox_data")
    profiles_file = str(tmp_path / "profiles.json")
    monkeypatch.setenv("FOXPROFILE_DATA_DIR", data_dir)
    monkeypatch.setenv("FOXPROFILE_PROFILES_FILE", profiles_file)

    import src.core.config as cfg
    import src.services.profile.manager as mgr_mod

    monkeypatch.setattr(cfg, "DATA_DIR", data_dir)
    monkeypatch.setattr(cfg, "PROFILES_FILE", profiles_file)
    monkeypatch.setattr(mgr_mod, "DATA_DIR", data_dir)
    monkeypatch.setattr(mgr_mod, "PROFILES_FILE", profiles_file)
    return mgr_mod, tmp_path / "profiles.json"


def _profile(name: str, **extra) -> dict:
    data = {"name": name, "proxy": "192.0.2.1:8080", "os_type": "windows"}
    data.update(extra)
    return data


def test_bad_entry_and_scalar_key_are_skipped_good_entries_survive(
    manager_module, monkeypatch, caplog
):
    mgr_mod, profiles_file = manager_module
    profiles_file.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "good1": _profile("good1"),
                "bad": _profile("bad"),
                "good2": _profile("good2", os_type="macos"),
            }
        ),
        encoding="utf-8",
    )

    real_profile = mgr_mod.Profile

    def factory(**kwargs):
        if kwargs.get("name") == "bad":
            raise ValueError("this entry is broken")
        return real_profile(**kwargs)

    monkeypatch.setattr(mgr_mod, "Profile", factory)

    with caplog.at_level(logging.WARNING, logger="profile.manager"):
        pm = mgr_mod.ProfileManager()

    assert set(pm.profiles) == {"good1", "good2"}
    assert pm.profiles["good2"].os_type == "macos"
    assert "schema_version" not in pm.profiles
    assert "bad" not in pm.profiles
    assert "Skipping unreadable profile 'bad'" in caplog.text
    assert "schema_version" in caplog.text


def test_null_config_does_not_drop_any_profile(manager_module):
    mgr_mod, profiles_file = manager_module
    profiles_file.write_text(
        json.dumps(
            {
                "alice": {"name": "alice", "config": None},
                "bob": _profile("bob"),
            }
        ),
        encoding="utf-8",
    )

    pm = mgr_mod.ProfileManager()

    assert set(pm.profiles) == {"alice", "bob"}
    assert pm.profiles["alice"].os_type == "windows"


def test_corrupt_json_refuses_to_load_and_leaves_the_file_byte_identical(manager_module):
    mgr_mod, profiles_file = manager_module
    original = b"{ this is not json"
    profiles_file.write_bytes(original)

    with pytest.raises(ProfileDataError) as exc:
        mgr_mod.ProfileManager()

    message = str(exc.value)
    assert str(profiles_file) in message
    assert "untouched" in message
    assert profiles_file.read_bytes() == original
    assert not profiles_file.with_suffix(".json.tmp").exists()


@pytest.mark.parametrize("payload", [b'["not", "a", "profile", "map"]', b'"hello"', b"42", b"null"])
def test_top_level_non_mapping_refuses_to_load(manager_module, payload):
    mgr_mod, profiles_file = manager_module
    profiles_file.write_bytes(payload)

    with pytest.raises(ProfileDataError) as exc:
        mgr_mod.ProfileManager()

    assert str(profiles_file) in str(exc.value)
    assert "untouched" in str(exc.value)
    assert profiles_file.read_bytes() == payload


def test_all_unreadable_entries_refuse_to_load_and_leave_the_file_unchanged(manager_module):
    mgr_mod, profiles_file = manager_module
    profiles_file.write_text(
        json.dumps(
            {
                "alice": {"name": "someone-else"},
                "bob": {"name": "bob-renamed"},
            }
        ),
        encoding="utf-8",
    )
    # Both entries are objects but neither can be registered: names do not
    # match their keys. Starting empty would overwrite them on the next save.
    original = profiles_file.read_bytes()

    with pytest.raises(ProfileDataError) as exc:
        mgr_mod.ProfileManager()

    assert "Cannot read any of the 2 profile entries" in str(exc.value)
    assert profiles_file.read_bytes() == original


def test_registry_with_only_non_object_values_starts_empty(manager_module, caplog):
    mgr_mod, profiles_file = manager_module
    original = b'{"schema_version": 2, "note": "no profiles here"}'
    profiles_file.write_bytes(original)

    with caplog.at_level(logging.WARNING, logger="profile.manager"):
        pm = mgr_mod.ProfileManager()

    assert pm.profiles == {}
    assert "schema_version" in caplog.text
    assert "note" in caplog.text
    assert profiles_file.read_bytes() == original


def test_save_refuses_to_replace_a_non_empty_file_with_an_empty_registry(manager_module):
    mgr_mod, profiles_file = manager_module
    profiles_file.write_text(json.dumps({"alice": _profile("alice")}), encoding="utf-8")
    pm = mgr_mod.ProfileManager()
    original = profiles_file.read_bytes()

    pm.profiles.clear()
    with pytest.raises(ProfileDataError):
        pm.save_profiles()

    assert profiles_file.read_bytes() == original
    assert not profiles_file.with_suffix(".json.tmp").exists()


def test_deleting_the_last_profile_may_write_an_empty_registry(manager_module):
    mgr_mod, profiles_file = manager_module
    pm = mgr_mod.ProfileManager()
    assert pm.add_profile("alice", "", "windows")

    assert pm.delete_profile("alice")

    assert json.loads(profiles_file.read_text(encoding="utf-8")) == {}
