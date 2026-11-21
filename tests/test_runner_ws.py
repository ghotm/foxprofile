import sys
import types

from src.models.profile import Profile
from src.services.browser.runner import humanize_browser, own_page_index, session_ended


def test_own_page_is_created_when_context_empty():
    assert own_page_index([]) is None


def test_own_page_is_the_first_when_pages_exist():
    assert own_page_index([object()]) == 0


def test_session_ends_only_when_no_pages_left():
    assert session_ended(0) is True
    assert session_ended(1) is False


def test_captcha_addons_are_off_by_default():
    from src.services.browser.captcha import addons_for

    assert addons_for(Profile(name="alice")) == []


def test_humanize_attaches_the_raw_setting(monkeypatch):
    # attach() normalizes its argument itself; handing it a normalized value
    # raises ValueError. Lock the raw form so a later "fix" cannot break it.
    calls = []
    module = types.ModuleType("camoufox.humanize")
    module.attach = lambda target, setting, os: calls.append((target, setting, os))
    monkeypatch.setitem(sys.modules, "camoufox.humanize", module)

    browser = object()
    humanize_browser(browser, "windows")

    assert calls == [(browser, True, "windows")]


def test_missing_humanize_module_does_not_fail_the_launch(monkeypatch):
    # camoufox 0.5.9 (the pinned release) ships no humanize module.
    monkeypatch.setitem(sys.modules, "camoufox.humanize", None)

    humanize_browser(object(), "windows")
