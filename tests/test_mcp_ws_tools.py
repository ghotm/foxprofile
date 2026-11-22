"""Tests for the MCP ws/captcha tools (task 10)."""

import asyncio
import io
import urllib.error

import pytest

from src.mcp_server import server


def run(coro):
    return asyncio.run(coro)


def _tool_names():
    return {t.name for t in run(server.mcp.list_tools())}


def test_ws_tools_are_registered():
    names = _tool_names()
    assert {"browser_get_ws", "browser_ws_lock", "browser_ws_unlock"} <= names
    assert {"browser_export_ws_state", "browser_detect_captcha", "browser_solve_captcha"} <= names


def test_profile_delete_and_settings_tools_are_registered():
    names = _tool_names()
    assert {"delete_profile", "get_settings", "update_settings"} <= names


def test_create_profile_sends_flags(monkeypatch):
    calls = []
    monkeypatch.setattr(server, "_request", lambda *a, **k: calls.append((a, k)) or {})
    run(server.create_profile("alice", novnc=True, captcha=False))
    body = calls[0][0][2]
    assert body["novnc"] is True and body["captcha"] is False


def test_create_profile_defaults_flags_false(monkeypatch):
    calls = []
    monkeypatch.setattr(server, "_request", lambda *a, **k: calls.append((a, k)) or {})
    run(server.create_profile("alice"))
    body = calls[0][0][2]
    assert body["novnc"] is False and body["captcha"] is False


def test_update_profile_only_proxy_omits_flags(monkeypatch):
    # R30: a client changing only the proxy must not silently toggle the switches.
    calls = []
    monkeypatch.setattr(server, "_request", lambda *a, **k: calls.append((a, k)) or {})
    run(server.update_profile("alice", proxy="socks5://1.2.3.4:1080"))
    body = calls[0][0][2]
    assert body["proxy"] == "socks5://1.2.3.4:1080"
    assert "novnc" not in body and "captcha" not in body


def test_update_profile_sends_explicit_flags(monkeypatch):
    calls = []
    monkeypatch.setattr(server, "_request", lambda *a, **k: calls.append((a, k)) or {})
    run(server.update_profile("alice", novnc=True, captcha=True))
    body = calls[0][0][2]
    assert body["novnc"] is True and body["captcha"] is True


def test_create_profile_sends_click_stealth(monkeypatch):
    calls = []
    monkeypatch.setattr(server, "_request", lambda *a, **k: calls.append((a, k)) or {})
    run(server.create_profile("alice", click_stealth=True))
    body = calls[0][0][2]
    assert body["click_stealth"] is True


def test_update_profile_sends_click_stealth_only_when_set(monkeypatch):
    # An omitted click_stealth must stay out of the body (no silent switch-off),
    # but an explicit False must still be sent.
    calls = []
    monkeypatch.setattr(server, "_request", lambda *a, **k: calls.append((a, k)) or {})
    run(server.update_profile("alice", proxy="socks5://1.2.3.4:1080"))
    assert "click_stealth" not in calls[0][0][2]

    run(server.update_profile("alice", click_stealth=False))
    body = calls[1][0][2]
    assert "click_stealth" in body and body["click_stealth"] is False


def test_navigate_always_sends_handle_challenge(monkeypatch):
    # The REST default is False; pass it through explicitly so a future tri-state
    # change cannot silently drop it.
    calls = []
    monkeypatch.setattr(server, "_request", lambda *a, **k: calls.append((a, k)) or {})
    run(server.browser_navigate("alice", "https://example.com"))
    body = calls[0][0][2]
    assert body["handle_challenge"] is False

    run(server.browser_navigate("alice", "https://example.com", handle_challenge=True))
    body = calls[1][0][2]
    assert body["handle_challenge"] is True


def test_get_ws_uses_get_endpoint(monkeypatch):
    calls = []
    monkeypatch.setattr(server, "_request", lambda *a, **k: calls.append((a, k)) or {})
    assert run(server.browser_get_ws("al/ice")) == {}
    method, path = calls[0][0][:2]
    assert (method, path) == ("GET", "/browser/al%2Fice/ws")


def test_ws_lock_post_and_unlock_delete(monkeypatch):
    calls = []
    monkeypatch.setattr(server, "_request", lambda *a, **k: calls.append((a, k)) or {})
    run(server.browser_ws_lock("alice"))
    assert calls[-1][0][:2] == ("POST", "/browser/alice/ws-lock")
    run(server.browser_ws_unlock("alice"))
    assert calls[-1][0][:2] == ("DELETE", "/browser/alice/ws-lock")


def test_ws_lock_docs_describe_the_real_behaviour():
    lock_doc = server.browser_ws_lock.__doc__ or ""
    unlock_doc = server.browser_ws_unlock.__doc__ or ""
    get_doc = server.browser_get_ws.__doc__ or ""

    # The lock is not mutual exclusion: it only makes REST/MCP launch and page
    # actions answer 409, and repeat calls are idempotent.
    assert "does not prevent other" in lock_doc
    assert "idempotent" in lock_doc
    assert "profile_busy" in lock_doc

    # Unlock clears the explicit lock; connected external clients still count.
    assert "external WebSocket client" in unlock_doc
    assert "409" in unlock_doc

    # `locked` is the union of the explicit lock and connected clients.
    assert "explicitly locked" in get_doc
    assert "external" in get_doc

    for doc in (lock_doc, unlock_doc, get_doc):
        assert "no other client can connect" not in doc


def test_export_ws_state_uses_get_endpoint(monkeypatch):
    calls = []
    monkeypatch.setattr(server, "_request", lambda *a, **k: calls.append((a, k)) or {})
    assert run(server.browser_export_ws_state("alice")) == {}
    assert calls[0][0][:2] == ("GET", "/browser/alice/ws-state")


def test_detect_captcha_posts_without_body(monkeypatch):
    calls = []
    monkeypatch.setattr(server, "_request", lambda *a, **k: calls.append((a, k)) or {})
    assert run(server.browser_detect_captcha("alice")) == {}
    method, path = calls[0][0][:2]
    assert (method, path) == ("POST", "/browser/alice/page/detect-captcha")
    assert len(calls[0][0]) == 2 and not calls[0][1]  # no body sent


def test_solve_captcha_passes_kind(monkeypatch):
    calls = []
    monkeypatch.setattr(server, "_request", lambda *a, **k: calls.append((a, k)) or {})
    assert run(server.browser_solve_captcha("alice", "turnstile")) == {}
    method, path = calls[0][0][:2]
    assert (method, path) == ("POST", "/browser/alice/page/solve-captcha")
    assert calls[0][0][2] == {"kind": "turnstile"}


def test_delete_profile_uses_delete_endpoint(monkeypatch):
    calls = []
    response = {"message": "Profile 'al/ice' deleted"}
    monkeypatch.setattr(server, "_request", lambda *a, **k: calls.append((a, k)) or response)
    assert run(server.delete_profile("al/ice")) == response
    method, path = calls[0][0][:2]
    assert (method, path) == ("DELETE", "/profiles/al%2Fice")
    assert len(calls[0][0]) == 2 and not calls[0][1]  # no body sent


def test_delete_profile_turns_404_into_foxprofile_error(monkeypatch):
    def raise_404(*args, **kwargs):
        raise urllib.error.HTTPError(
            "http://127.0.0.1:8000/api/v1/profiles/ghost",
            404,
            "Not Found",
            None,
            io.BytesIO(b'{"detail": "Profile not found"}'),
        )

    monkeypatch.setattr(server.urllib.request, "urlopen", raise_404)
    with pytest.raises(server.FoxProfileError) as excinfo:
        run(server.delete_profile("ghost"))
    # Same shape as every other tool: status code plus the API's own detail.
    assert "404" in str(excinfo.value)
    assert "Profile not found" in str(excinfo.value)


def test_get_settings_uses_get_endpoint(monkeypatch):
    calls = []
    response = {"idle_release_minutes": 30}
    monkeypatch.setattr(server, "_request", lambda *a, **k: calls.append((a, k)) or response)
    assert run(server.get_settings()) == response
    method, path = calls[0][0][:2]
    assert (method, path) == ("GET", "/settings")
    assert len(calls[0][0]) == 2 and not calls[0][1]  # no body sent


def test_update_settings_sends_zero_in_body(monkeypatch):
    # 0 means "off"; a truthiness filter would drop it and leave the old value.
    calls = []
    monkeypatch.setattr(server, "_request", lambda *a, **k: calls.append((a, k)) or {})
    run(server.update_settings(0))
    method, path = calls[0][0][:2]
    assert (method, path) == ("PATCH", "/settings")
    assert calls[0][0][2] == {"idle_release_minutes": 0}


def test_update_settings_passes_value_and_response_through(monkeypatch):
    calls = []
    response = {"idle_release_minutes": 15}
    monkeypatch.setattr(server, "_request", lambda *a, **k: calls.append((a, k)) or response)
    assert run(server.update_settings(15)) == response
    assert calls[0][0][:2] == ("PATCH", "/settings")
    assert calls[0][0][2] == {"idle_release_minutes": 15}


def test_update_settings_turns_422_into_foxprofile_error(monkeypatch):
    def raise_422(*args, **kwargs):
        raise urllib.error.HTTPError(
            "http://127.0.0.1:8000/api/v1/settings",
            422,
            "Unprocessable Entity",
            None,
            io.BytesIO(
                b'{"detail": [{"loc": ["body", "idle_release_minutes"], '
                b'"msg": "Input should be less than or equal to 1440"}]}'
            ),
        )

    monkeypatch.setattr(server.urllib.request, "urlopen", raise_422)
    with pytest.raises(server.FoxProfileError) as excinfo:
        run(server.update_settings(5000))
    assert "422" in str(excinfo.value)
    assert "less than or equal to 1440" in str(excinfo.value)
