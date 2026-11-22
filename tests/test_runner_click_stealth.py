"""click_stealth 接入启动参数：只有开关打开时才注入 forceScopeAccess。

forceScopeAccess 让 page.evaluate 以 system principal 运行，页面上的求值
代码因此带 chrome 权限，所以默认关闭，且两条启动路径（run_ws / run_browser）
必须一致。
"""

import asyncio
import types

import pytest

from src.models.profile import Profile
from src.services.browser import runner
from src.services.browser.runner import _apply_click_stealth

# ---------------------------------------------------------------------------
# 纯函数本身
# ---------------------------------------------------------------------------


def test_the_switch_off_adds_no_keys():
    options = {"headless": False, "os": "windows"}

    merged = _apply_click_stealth(options, Profile(name="p"))

    assert merged == options
    assert "config" not in merged
    assert "i_know_what_im_doing" not in merged


def test_the_switch_off_returns_an_equal_dict_without_mutating_the_input():
    options = {"headless": False}

    _apply_click_stealth(options, Profile(name="p"))

    assert options == {"headless": False}


def test_the_switch_on_injects_force_scope_access():
    merged = _apply_click_stealth({"headless": False}, Profile(name="p", click_stealth=True))

    assert merged["config"] == {"forceScopeAccess": True}
    # 静音 Camoufox 因权限提升发出的 LeakWarning。
    assert merged["i_know_what_im_doing"] is True
    assert merged["headless"] is False


def test_the_switch_on_does_not_mutate_the_input():
    options = {"headless": False}

    merged = _apply_click_stealth(options, Profile(name="p", click_stealth=True))

    assert merged is not options
    assert options == {"headless": False}


def test_an_existing_config_is_merged_not_replaced():
    options = {"config": {"other": 1}}

    merged = _apply_click_stealth(options, Profile(name="p", click_stealth=True))

    assert merged["config"] == {"other": 1, "forceScopeAccess": True}
    # 原 dict 里的 config 也不能被原地改写。
    assert options["config"] == {"other": 1}


# ---------------------------------------------------------------------------
# 两条启动路径都接到同一个纯函数上
# ---------------------------------------------------------------------------


class _FakeDisplay:
    def __init__(self, *_args, **_kwargs):
        self.proc = types.SimpleNamespace(pid=4242)

    def get(self) -> str:
        return ":99"

    def kill(self) -> None:
        return None


def _capture_launch(monkeypatch, tmp_path, path: str, click_stealth: bool) -> dict:
    """跑到启动为止，捕获传给 camoufox 的启动参数；不真的启动浏览器。"""
    seen: dict = {}

    def stop(**kwargs):
        seen.update(kwargs)
        raise RuntimeError("stop after the launch options")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        runner, "load_profile", lambda name: Profile(name=name, click_stealth=click_stealth)
    )
    monkeypatch.setattr(runner, "load_or_create", lambda *_a, **_k: {})
    monkeypatch.setattr(runner, "exit_ip", lambda *_a, **_k: "203.0.113.7")
    monkeypatch.setattr(runner, "stable_locale", lambda *_a, **_k: "en-US")
    monkeypatch.setattr(runner, "pin_geoip_locale", lambda _locale: None)
    monkeypatch.setattr(runner, "addons_for", lambda _profile: [])
    monkeypatch.setattr(runner, "parse_proxy", lambda _proxy: None)
    monkeypatch.setattr(runner, "HEADLESS", False)
    monkeypatch.setattr(runner.config, "WS_MODE", False)  # 桌面路径不转到 run_ws

    if path == "ws":
        monkeypatch.setattr(runner, "VirtualDisplay", _FakeDisplay)
        monkeypatch.setattr(runner.xvfb, "sweep_stale", lambda: None)
        monkeypatch.setattr(runner.xvfb, "record", lambda *_a, **_k: None)
        monkeypatch.setattr(runner.xvfb, "clear", lambda: None)
        monkeypatch.setattr(runner, "launch_options", stop)
        run = runner.run_ws
    else:
        monkeypatch.setattr(runner, "AsyncCamoufox", stop)
        run = runner.run_browser

    assert asyncio.run(run("p", "None", "windows")) == 1
    assert seen, f"{path} 路径没有走到启动"
    return seen


@pytest.mark.parametrize("path", ["ws", "browser"])
def test_the_launch_is_unchanged_when_the_switch_is_off(monkeypatch, tmp_path, path):
    seen = _capture_launch(monkeypatch, tmp_path, path, click_stealth=False)

    assert "config" not in seen
    assert "i_know_what_im_doing" not in seen


@pytest.mark.parametrize("path", ["ws", "browser"])
def test_the_launch_carries_force_scope_access_when_the_switch_is_on(monkeypatch, tmp_path, path):
    seen = _capture_launch(monkeypatch, tmp_path, path, click_stealth=True)

    assert seen["config"] == {"forceScopeAccess": True}
    assert seen["i_know_what_im_doing"] is True


@pytest.mark.parametrize("path", ["ws", "browser"])
def test_the_switch_only_adds_the_two_new_keys(monkeypatch, tmp_path, path):
    """开与关的启动参数除 per-profile 权限键外逐键相等。"""
    off = _capture_launch(monkeypatch, tmp_path, path, click_stealth=False)
    on = _capture_launch(monkeypatch, tmp_path, path, click_stealth=True)

    stripped = {k: v for k, v in on.items() if k not in ("config", "i_know_what_im_doing")}
    assert stripped == off
