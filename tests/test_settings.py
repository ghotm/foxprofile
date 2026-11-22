import json

import pytest

from src.core import config as config_mod
from src.core import settings as settings_mod
from src.core.settings import SettingsStore


@pytest.fixture
def settings_path(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(config_mod, "SETTINGS_FILE", str(path))
    return path


def test_default_is_sixty_minutes(settings_path):
    assert SettingsStore().idle_release_minutes == 60


def test_env_value_is_the_initial_default(settings_path, monkeypatch):
    monkeypatch.setattr(config_mod, "IDLE_RELEASE_MINUTES", 15)
    assert SettingsStore().idle_release_minutes == 15


def test_zero_is_saved_and_read_back(settings_path):
    store = SettingsStore()
    store.set_idle_release_minutes(0)

    assert store.idle_release_minutes == 0
    assert json.loads(settings_path.read_text(encoding="utf-8")) == {"idle_release_minutes": 0}
    # 0 must survive a restart too: it is "off", not "unset".
    assert SettingsStore().idle_release_minutes == 0


def test_saved_value_wins_over_the_env_default(settings_path, monkeypatch):
    store = SettingsStore()
    store.set_idle_release_minutes(5)
    monkeypatch.setattr(config_mod, "IDLE_RELEASE_MINUTES", 90)

    assert SettingsStore().idle_release_minutes == 5


@pytest.mark.parametrize("value", [-1, 1441, 99999])
def test_out_of_range_values_are_refused(settings_path, value):
    store = SettingsStore()
    with pytest.raises(ValueError):
        store.set_idle_release_minutes(value)
    assert store.idle_release_minutes == 60
    assert not settings_path.exists()


def test_corrupt_file_falls_back_to_the_default(settings_path):
    settings_path.write_text("{not json", encoding="utf-8")

    assert SettingsStore().idle_release_minutes == 60


def test_unusable_value_in_the_file_falls_back_to_the_default(settings_path):
    settings_path.write_text(json.dumps({"idle_release_minutes": "soon"}), encoding="utf-8")

    assert SettingsStore().idle_release_minutes == 60


def test_save_is_atomic_and_leaves_no_temp_file(settings_path):
    store = SettingsStore()
    store.set_idle_release_minutes(90)

    assert json.loads(settings_path.read_text(encoding="utf-8")) == {"idle_release_minutes": 90}
    assert not settings_path.with_suffix(".json.tmp").exists()
    assert settings_mod.IDLE_RELEASE_MAX == 1440
