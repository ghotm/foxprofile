import importlib

from src.core import config


def test_ws_defaults(monkeypatch):
    monkeypatch.delenv("FOXPROFILE_WS_PORT", raising=False)
    monkeypatch.delenv("FOXPROFILE_WS_INTERNAL_PORT", raising=False)
    monkeypatch.delenv("FOXPROFILE_PUBLIC_WS_HOST", raising=False)
    monkeypatch.delenv("FOXPROFILE_NOVNC_RESOLUTION", raising=False)
    monkeypatch.delenv("FOXPROFILE_WS_MODE", raising=False)
    # R12: reload after clearing the env, otherwise the values read at process
    # start stay on the module and the test proves nothing.
    importlib.reload(config)

    assert config.WS_PORT == 9300
    assert config.WS_INTERNAL_PORT == 9301
    assert config.PUBLIC_WS_HOST == ""
    assert config.NOVNC_RESOLUTION == "1280x800x24"
    assert config.WS_MODE is False


def test_ws_mode_env(monkeypatch):
    monkeypatch.setenv("FOXPROFILE_WS_MODE", "1")

    assert importlib.reload(config).WS_MODE is True

    # Leave the module on the defaults again so this reload cannot leak into
    # later tests in the same session.
    monkeypatch.delenv("FOXPROFILE_WS_MODE")
    assert importlib.reload(config).WS_MODE is False
