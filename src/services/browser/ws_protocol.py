"""Classify Playwright protocol frames for the shared WebSocket gatekeeper.

A profile serves one persistent Camoufox browser to every public client that
connects. Creating a context (or a page on the browser, which implicitly
creates one) would move the profile out from under the other clients, and
closing the shared browser or its context would end their sessions, so those
frames are rejected with ``ProfileBusyError``. ``Browser.close`` is instead
answered locally with an empty result: the client sees a clean close while
the shared server keeps running.

Objects are addressed by opaque guids, so the type behind a guid is learned
from the ``__create__`` / ``__dispose__`` events Playwright sends.
``metadata.apiName`` names the same operation even when the guid is unknown;
its spelling follows the client, so Node sends ``browser.newPage`` (Playwright
lowercases the class) while Python sends ``AsyncBrowser.new_page``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

BUSY_MESSAGE = "This profile is locked by another client; use the REST API for shared actions."
BUSY_ERROR_NAME = "ProfileBusyError"

DecisionKind = Literal["forward", "reject", "forge_success"]

_LEARNED_TYPES = frozenset({"Browser", "BrowserContext", "Page"})
# Calls that create a browser context, spelled exactly as each client sends
# them. Playwright lowercases the first letter of the apiName's class for Node
# clients (``browser.newPage``, ``browserContext.close``), while Python sends
# ``Browser.new_page`` / ``AsyncBrowser.new_page``. ``newPage`` on a Browser
# creates a context implicitly, so it is guarded as well. Matching is exact:
# a substring test would also catch ``browserContext.newPage``.
_CONTEXT_APIS = frozenset(
    {
        "browser.newContext",
        "browser.newPage",
        "browser._newContextForReuse",
        "Browser.new_context",
        "Browser.new_page",
        "AsyncBrowser.new_context",
        "AsyncBrowser.new_page",
    }
)
_BROWSER_CLOSES = frozenset({"browser.close", "Browser.close", "AsyncBrowser.close"})
_CONTEXT_CLOSES = frozenset(
    {"browserContext.close", "BrowserContext.close", "AsyncBrowserContext.close"}
)
_CONTEXT_METHODS = frozenset({"newContext", "newPage", "_newContextForReuse"})


@dataclass(frozen=True)
class Decision:
    """What the gatekeeper does with one client frame."""

    kind: DecisionKind
    error_name: str | None = None
    message: str = ""
    forged_result: dict[str, Any] | None = None


class GuidRegistry:
    """The protocol object types announced on one connection."""

    def __init__(self) -> None:
        self._types: dict[str, str] = {}

    def observe(self, message: dict[str, Any]) -> None:
        """Learn an object's type from its ``__create__`` / ``__dispose__`` event."""
        guid = message.get("guid")
        if not isinstance(guid, str) or not guid:
            return
        method = message.get("method")
        if method == "__create__":
            params = message.get("params")
            type_name = params.get("type") if isinstance(params, dict) else None
            if isinstance(type_name, str) and type_name in _LEARNED_TYPES:
                self._types[guid] = type_name
        elif method == "__dispose__":
            self._types.pop(guid, None)

    def type_of(self, guid: str | None) -> str | None:
        if not guid:
            return None
        return self._types.get(guid)

    def set_browser(self, guid: str) -> None:
        """Record the browser guid learned from the ``initialize`` response."""
        if guid:
            self._types[guid] = "Browser"


def _api_name(message: dict[str, Any]) -> str:
    metadata = message.get("metadata")
    name = metadata.get("apiName") if isinstance(metadata, dict) else None
    return name if isinstance(name, str) else ""


def _reject() -> Decision:
    return Decision("reject", error_name=BUSY_ERROR_NAME, message=BUSY_MESSAGE)


def _forge_success() -> Decision:
    return Decision("forge_success", forged_result={})


def decide(message: dict[str, Any], registry: GuidRegistry) -> Decision:
    """Classify one client frame as forward, reject, or forge_success."""
    api_name = _api_name(message)
    if api_name in _CONTEXT_APIS:
        return _reject()
    if api_name in _BROWSER_CLOSES:
        return _forge_success()
    if api_name in _CONTEXT_CLOSES:
        return _reject()

    method = message.get("method")
    object_type = registry.type_of(message.get("guid"))
    if method in _CONTEXT_METHODS and object_type == "Browser":
        return _reject()
    if method == "close":
        if object_type == "Browser":
            return _forge_success()
        if object_type == "BrowserContext":
            return _reject()
    return Decision("forward")
