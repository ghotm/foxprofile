import json

from src.models.profile import Profile
from src.services.profile.manager import ProfileManager


def test_old_profile_file_loads_new_flags_as_false(tmp_path, monkeypatch):
    data = {"alice": {"name": "alice", "proxy": "", "os_type": "windows", "engine": "camoufox"}}
    (tmp_path / "profiles.json").write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("src.services.profile.manager.PROFILES_FILE", "profiles.json")
    pm = ProfileManager()
    assert pm.profiles["alice"].novnc is False
    assert pm.profiles["alice"].captcha is False


def test_update_profile_keeps_flags_when_not_given(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("src.services.profile.manager.PROFILES_FILE", "profiles.json")
    pm = ProfileManager()
    pm.add_profile("bob", "", "windows", None, None, "camoufox", novnc=True, captcha=False)
    pm.update_profile("bob", "bob", "", "windows", None, None, novnc=True, captcha=True)
    assert pm.profiles["bob"].captcha is True
    assert Profile(**pm.profiles["bob"].to_dict()).novnc is True
