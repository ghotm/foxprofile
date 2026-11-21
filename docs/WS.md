# WebSocket access to a running profile

FoxProfile can expose a running profile as a Playwright WebSocket endpoint. An
external script connects to it and works inside the same browser as the web
panel, the REST API and MCP: same device fingerprint, same proxy, same timezone
and locale, same cookies and logins. There is one browser and one persistent
context per profile, not one browser per client.

This page is the client contract. The REST endpoints are also listed in the
running app's `/docs`; the deployment steps are in [DEPLOY.md](DEPLOY.md).

## Requirements

- Server mode (`python -m src.server`), where `FOXPROFILE_WS_MODE` is set to `1`
  automatically. In the desktop app (`python -m src.main`) there is no shared
  endpoint, so `GET /api/v1/browser/{name}/ws` returns 404.
- A running profile. Launch it with `POST /api/v1/browser/{name}/launch` and
  wait until the response says it started.
- An API token (`FOXPROFILE_API_TOKEN`) when the API is reachable from another
  machine. The same token protects the WebSocket path.
- The current implementation is for Camoufox profiles. A Chrome profile is
  refused with **400** `engine_not_supported: WebSocket access requires a
  camoufox profile` on `ws`, `ws-lock` and `ws-state`, and with **400**
  `engine_not_supported: noVNC requires a camoufox profile` on the noVNC view.
  See [Status order](#status-order) for the checks that run before this one.
- The gatekeeper listens on `FOXPROFILE_API_HOST`, the same interface as the
  REST API. The default `127.0.0.1` makes port `9300` local only; the Docker
  image sets `0.0.0.0`.

## Endpoint

```text
ws://<host>:<FOXPROFILE_WS_PORT>/p/<profile-name>?token=<API token>
```

The port defaults to `9300`. The host is `FOXPROFILE_PUBLIC_WS_HOST` when set;
otherwise FoxProfile uses the `Host` header of the REST request that asked for
the endpoint (without its port). Ask the API instead of assembling the URL by
hand:

```bash
curl -H "Authorization: Bearer $FOXPROFILE_API_TOKEN" \
  http://192.0.2.10:8000/api/v1/browser/demo/ws
```

```json
{"name": "demo", "url": "ws://192.0.2.10:9300/p/demo?token=<API token>", "locked": false}
```

- The profile name and the token are percent-encoded in the URL.
- The token is in the query string because Playwright's `connect()` cannot send
  a custom HTTP header on the WebSocket handshake.
- The URL is plain `ws://`. Keep the port on a trusted network or VPN, or
  terminate TLS yourself; the REST API does not currently build `wss://` URLs.
- A missing or wrong token is refused with HTTP 401 before the WebSocket
  handshake (when `FOXPROFILE_API_TOKEN` is configured). A name that is not
  exposed is refused with HTTP 404.

## REST contract

All paths are under `/api/v1` and need `Authorization: Bearer <token>`.

| Method | Path | Response |
| --- | --- | --- |
| `GET` | `/browser/{name}/ws` | `{"name", "url", "locked"}` |
| `POST` | `/browser/{name}/ws-lock` | `{"name", "locked"}` |
| `DELETE` | `/browser/{name}/ws-lock` | `{"name", "locked"}` |
| `GET` | `/browser/{name}/ws-state` | Storage state (cookies and localStorage) for a manual backup |
| `POST` | `/browser/{name}/page/detect-captcha` | `{"type"}` |
| `POST` | `/browser/{name}/page/solve-captcha` | `{"solved", "type"}` |

### Status order

The checks run in this order; the 400 is about the engine, not the browser state.

1. **Profile missing** → **404** `Profile '<name>' not found`. This runs first,
   before the engine check.
2. **Profile exists but is not Camoufox** → **400**
   `engine_not_supported: WebSocket access requires a camoufox profile`. This
   applies to all three WebSocket paths below, whether or not the browser is
   running.
3. **Endpoint-specific checks:**
   - `GET /browser/{name}/ws`: not running → **404**
     `Browser is not running`; running but not registered with the gatekeeper
     (desktop mode, or the browser is still starting) → **404**
     `WebSocket access is not available for this profile`.
   - `POST` / `DELETE /browser/{name}/ws-lock`: no running check; the merged
     lock state is returned.
   - `GET /browser/{name}/ws-state`: not running → **409**
     `Browser is not running` (from the control layer).

A missing profile is therefore still 404, even for `/ws`; the engine check only
runs after the profile has been found.

The two CAPTCHA endpoints start with the same two steps: 404 for a missing
profile, then 400 `engine_not_supported: captcha solving requires a camoufox
profile` for Chrome. Their remaining checks are under
[CAPTCHA detection and solving](#captcha-detection-and-solving).

`POST /browser/{name}/ws-lock` reserves the profile for an external workflow.
`DELETE` releases the reservation. Both are idempotent and return the merged
state:

- `locked` is true while an explicit lock is held **or** at least one external
  WebSocket client is attached. After `DELETE`, `locked` can therefore still be
  true because a client is connected.
- While `locked` is true, the REST launch endpoint and every
  `/browser/{name}/page/...` action answer **409** with
  `{"detail": "profile_busy"}`.
- The lock does **not** prevent other external WebSocket clients from
  connecting. Sharing the same page between clients is a feature; agree between
  your scripts who does what.

`GET /browser/{name}/ws-state` exports the storage state of the running context
for a manual backup. Cookies live in the persistent profile and are written when
the session ends, so this export is not needed for normal reuse.

### noVNC view

The live view is not a WebSocket endpoint for Playwright; it is a page on the
API port:

```text
http://<host>:8000/p/<name>/vnc?token=<API token>
```

- A missing or wrong API token → **401** `Missing or invalid noVNC token` (when
  `FOXPROFILE_API_TOKEN` is configured). The token is checked before anything
  else.
- A profile that does not exist → **404** `Profile '<name>' not found`.
- A Chrome profile → **400**
  `engine_not_supported: noVNC requires a camoufox profile`.
- A Camoufox profile that is not running, or that was launched without the
  noVNC switch → **404** `noVNC is not available for '<name>'`.

## Client lifecycle

These rules are enforced by the gatekeeper in front of the browser. Violating
them produces a Playwright error or a disconnect, never a damaged profile.

### Do not close the shared browser or context

- **`context.close()` is rejected** with a `ProfileBusyError`: the shared context
  is the profile's session and closing it would end every other client.
- **`browser.close()` does not stop the profile.** The gatekeeper answers it
  with a fake success, then disconnects that client. The browser and the other
  clients keep running.
- To end the profile, call `POST /api/v1/browser/{name}/stop`. That closes the
  browser, saves the tabs, and drops every attached WebSocket client.

### Leaving a `with` block is a normal disconnect

Python's `with sync_playwright() ...:` sends `browser.close()` on exit. The
gatekeeper forges a success for that call, so the block exits cleanly: no
exception, no hang. This is expected and is not the same as stopping the
profile.

### Do not create a new context

`browser.new_context()` and `browser.new_page()` are rejected with a
`ProfileBusyError`, because both would move the client out of the shared
context. Use `browser.contexts[0]` and `context.new_page()` instead. That page
lives in the shared context, so cookies and logins stay with the profile.

### Closing the last page ends the session

A profile keeps one persistent context. Closing its **last** open page ends the
session: FoxProfile stops the profile (this is the same rule as the desktop
app). Cookies have already been written to disk at that point, so the next
launch still has them. Do not close the last page if you only want to
disconnect: just leave the `with` block.

### Profile stop closes every client

When the profile stops, for any reason, every downstream WebSocket client is
closed immediately instead of waiting for a network timeout.

## Input, concurrency and humanize

- Multiple clients share the page and see each other's changes. Keep individual
  operations short and atomic; use the `ws-lock` endpoints when a longer
  workflow must not be interrupted by REST or MCP actions.
- **External WebSocket input is not humanized.** Camoufox's `humanize` is
  attached by FoxProfile's own runner, so only REST and MCP actions (clicks,
  typing, scrolling) are humanized. Calls made from your WebSocket client are
  sent exactly as you write them.
- The REST/MCP page actions work on the profile's own page. They never pick a
  page created by an external client implicitly. Use the `tabs` endpoints (or
  MCP `browser_tab_select`) to switch explicitly.

## CAPTCHA detection and solving

Two REST endpoints and two MCP tools drive `playwright-captcha` on the
profile's page:

```text
POST /api/v1/browser/{name}/page/detect-captcha
  -> {"type": "turnstile"}        # or null when no supported CAPTCHA is shown

POST /api/v1/browser/{name}/page/solve-captcha
  {"kind": "turnstile"}
  -> {"solved": true, "type": "turnstile"}
```

`kind` is one of `turnstile`, `interstitial`, `recaptcha_v2`, `recaptcha_v3`,
`cutcaptcha`.

- The profile must have its **captcha** switch enabled (at creation or with
  `PATCH /profiles/{name}`). The switch is injected at launch, so restart the
  profile after changing it. Without the switch the endpoints answer **400**
  with `captcha is not enabled for this profile`.
- `turnstile` and `interstitial` are click-style and need no API key.
- `recaptcha_v2`, `recaptcha_v3` and `cutcaptcha` send the challenge to 2Captcha:
  set `FOXPROFILE_TWOCAPTCHA_API_KEY` on the server. Without the key the solve
  endpoint answers **400** with `TWOCAPTCHA_API_KEY is not set`.
- An unsupported `kind` in the request body is a **422** validation error. A
  kind the installed `playwright-captcha` version does not know is a **400**.
- While a Camoufox profile is locked, these endpoints answer **409** with
  `profile_busy`, like every other page action.
- CAPTCHA solving requires a Camoufox profile. The checks follow the same order
  as the WS endpoints: a missing profile is **404**, and a Chrome profile is
  **400** `engine_not_supported: captcha solving requires a camoufox profile`
  even when the browser is stopped or locked. For a Camoufox profile, a stopped
  browser is **409** `Browser is not running`, and a locked one is **409**
  `profile_busy`.

A WebSocket client can also import `playwright-captcha` and solve CAPTCHAs in
its own process, provided the profile was launched with its captcha switch on
(that is what injects the addon). The REST and MCP endpoints only operate on the
profile's own page.

## Example (Python)

`192.0.2.10` is the documentation address from RFC 5737 and
`example-token-not-real` is a placeholder. Replace both with your server and
token. Install `playwright` in the client environment (it does not have to be
the FoxProfile virtual environment).

```python
from playwright.sync_api import sync_playwright

WS_URL = "ws://192.0.2.10:9300/p/demo?token=example-token-not-real"

with sync_playwright() as p:
    browser = p.firefox.connect(WS_URL)
    context = browser.contexts[0]
    page = context.new_page()
    page.goto("https://example.com/")
    print(page.title())
    # Leaving the with block sends browser.close(). The gatekeeper answers it
    # with a fake success and disconnects this client; the profile keeps running.
```

Expected output is the page title, followed by a clean exit. If the profile is
not running, `connect()` fails; if another workflow holds the lock, page
actions from REST or MCP answer 409, while WebSocket connections still work.

To finish the session, stop the profile from REST or the panel:

```bash
curl -X POST -H "Authorization: Bearer $FOXPROFILE_API_TOKEN" \
  http://192.0.2.10:8000/api/v1/browser/demo/stop
```
