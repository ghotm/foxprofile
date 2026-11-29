<div align="center">
  <img src="src/assets/icon.png" width="112" alt="FoxProfile logo" />
  <h1>FoxProfile</h1>
  <p><strong>Free, open-source manager for anti-detect browser profiles</strong></p>
  <p>Per-profile device fingerprint, cookies and proxy · Two engines: Camoufox (Firefox) and Chrome · English and Chinese UI · REST API and MCP for automation</p>

  <p>
    <a href="https://github.com/chienbm98/foxprofile/actions/workflows/ci.yml"><img src="https://github.com/chienbm98/foxprofile/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
    <a href="https://github.com/chienbm98/foxprofile/releases/latest"><img src="https://img.shields.io/github/v/release/chienbm98/foxprofile" alt="Release" /></a>
    <img src="https://img.shields.io/badge/python-3.10%2B-blue" alt="Python 3.10+" />
    <img src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey" alt="Windows | macOS | Linux" />
    <a href="LICENSE"><img src="https://img.shields.io/github/license/chienbm98/foxprofile" alt="MIT License" /></a>
    <a href="https://buymeacoffee.com/chienbm98"><img src="https://img.shields.io/badge/Buy%20me%20a%20coffee-%E2%98%95-FFDD00?logo=buymeacoffee&logoColor=black" alt="Buy me a coffee" /></a>
  </p>

  <p>English · <a href="README.zh.md">中文</a></p>
  <p>
    <a href="#quick-start">Quick start</a> ·
    <a href="#features">Features</a> ·
    <a href="#rest-api">REST API</a> ·
    <a href="#mcp-let-ai-agents-drive-the-browser">MCP</a> ·
    <a href="#contributing">Contributing</a>
  </p>
</div>

![FoxProfile](docs/images/en/panel.png)

FoxProfile manages anti-detect browser profiles: each profile is a separate identity with its own device fingerprint, cookies, proxy, timezone and locale. The default browser is [Camoufox](https://github.com/daijro/camoufox), a Firefox build that spoofs fingerprints at the engine level; a Chrome engine based on [fingerprint-chromium](https://github.com/adryfish/fingerprint-chromium) is also available. It is a self-hosted alternative, on your machine or a VPS, to paid anti-detect browsers such as GoLogin, GPM or MoreLogin.

## Support

FoxProfile is free and open source, built in my spare time, and will stay that way. If it saves you time or money, you can buy me a coffee; it goes toward bug fixes, keeping up with upstream browser releases and faster replies on issues.

<a href="https://buymeacoffee.com/chienbm98"><img src="https://img.shields.io/badge/Buy%20me%20a%20coffee-%E2%98%95-FFDD00?style=for-the-badge&logo=buymeacoffee&logoColor=black" alt="Buy me a coffee" /></a>

## Contents

- [Support](#support)
- [Features](#features)
- [Requirements](#requirements)
- [Quick start](#quick-start)
- [Timezone, locale and Check IP](#timezone-locale-and-check-ip)
- [Server mode and web panel](#server-mode-and-web-panel)
- [Docker (single container)](#docker-single-container)
- [MCP: let AI agents drive the browser](#mcp-let-ai-agents-drive-the-browser)
- [Chrome engine](#chrome-engine)
- [Cookies and fingerprints](#cookies-and-fingerprints)
- [Configuration](#configuration)
- [REST API](#rest-api)
- [Development](#development)
- [Contributing](#contributing)
- [Responsible use](#responsible-use)
- [License](#license)
- [Acknowledgements](#acknowledgements)

## Features

- **Persistent per-profile fingerprint.** The first launch generates a device (screen, GPU, CPU cores, fonts, canvas/audio noise) and stores it; later launches reuse the same device. Generate a new one on demand.
- **Two engines.** Camoufox (Firefox, default) or Chrome (fingerprint-chromium), chosen when the profile is created. The Chrome build is downloaded automatically when needed.
- **Sessions that stick.** History, cookies and logins live in the profile directory; the tabs that were open are reopened on the next launch.
- **Per-profile proxy**: HTTP/HTTPS/SOCKS4/SOCKS5, with or without auth, including the `host:port:user:pass` format, plus a proxy checker.
- **Timezone and locale** follow the exit IP or can be pinned per profile. **Check IP** compares the exit IP across Cloudflare, ipinfo and ip-api and warns about country/timezone mismatches and datacenter IPs.
- **Cookie export/import** as Cookie-Editor / EditThisCookie JSON (GoLogin, GPM, Multilogin, the Cookie-Editor extension) and Netscape `cookies.txt` (yt-dlp, curl, wget).
- **Profile export/import** as ZIP, with or without browser data, to move profiles between machines. The fingerprint always travels with the profile.
- **A profile table built for scanning**: every row shows the engine, the emulated device, the proxy (credentials hidden), timezone/locale and the state. States differ in shape as well as colour: a violet double-ruled stamp with the launch time means running, a grey rule means starting, a struck red stamp means the launch failed.
- **Filters and search**: filter by running, with/without proxy and Chrome engine (with counts); search by name or proxy.
- **Bulk actions**: launch, stop or delete many profiles at once.
- **Idle release**: a running profile with no WebSocket client and no noVNC viewer attached is stopped after 60 minutes by default (graceful stop, cookies written to disk). Change the timeout in the panel or through `PATCH /api/v1/settings`; `0` disables it. Deliberately **not** exposed as an MCP tool: it is an operator setting, not something an agent should change.
- **MCP server** so AI agents (Claude, Cursor...) can launch profiles, browse, click, type and take screenshots.
- **Server mode + web panel** for VPS deployments: manage profiles and view their screens remotely, protected by a token.
- **Docker in one container.** `docker compose up -d --build` gives you the API, web panel, Firefox, Xvfb and the noVNC helpers, with profiles, cookies and logs persisted in `./data`.
- **Shared WebSocket sessions.** Connect Playwright straight to a running profile and use the same fingerprint, proxy, timezone, cookies and logins as the panel and MCP. One browser per profile, many clients, plus an explicit lock for exclusive work.
- **Per-profile noVNC.** Tick **noVNC** on a profile to watch and click through its live screen in the browser, at a real resolution, token-protected.
- **CAPTCHA solving.** A per-profile switch adds `playwright-captcha` to the launch: detect and solve Turnstile and Interstitial by clicking, or reCAPTCHA v2/v3 and CutCaptcha through a 2Captcha key. Available over REST and MCP.
- **REST API** with Swagger docs for scripting.
- **English** and Chinese UI, switchable inside the app (the web panel defaults to Chinese). Fonts are bundled, no network needed.

## Requirements

- Python 3.10+
- Windows, macOS or Linux (CI tests all three)
- A few hundred MB of free disk space for Camoufox and the GeoIP database, plus ~140-190 MB for the Chrome engine if you use it
- Docker with Compose v2 (optional, for the single-container deployment)

## Quick start

```bash
git clone https://github.com/chienbm98/foxprofile.git
cd foxprofile

python -m venv .venv
.venv\Scripts\activate          # Windows
source .venv/bin/activate       # Linux/macOS

pip install -r requirements.txt
python -m camoufox fetch
```

`camoufox fetch` downloads the Camoufox browser (a few hundred MB) from the Camoufox GitHub releases. The first profile launch also downloads a GeoIP database (~50 MB).

Run the web panel and API:

```bash
python -m src.server                     # http://127.0.0.1:8000
```

On Windows you can also double-click `run_foxprofile.bat`. Open `http://127.0.0.1:8000/` for the web panel and `http://127.0.0.1:8000/docs` for the API docs. Browsers run hidden by default.

## Timezone, locale and Check IP

By default, every launch looks up the exit IP (through the profile's proxy) and sets the timezone, locale and geolocation from it, on both engines; Camoufox also reports that IP over WebRTC. Worth knowing:

- **The automatic locale is picked once per country and then kept.** The first launch from a country draws it weighted by how many people speak each language there (a French IP gives `fr-FR` roughly 60% of the time, `en-FR`, `es-FR`… otherwise), and the profile keeps that locale on every later launch until its proxy moves to another country. Pin the locale if you want a specific one. "New fingerprint" also forgets the kept locale.
- **GeoIP databases disagree.** Cloudflare may place an IP in one country and Google in another, and Camoufox may pick a same-offset timezone with a different name (a Vietnamese IP gets `Asia/Bangkok` rather than `Asia/Ho_Chi_Minh`).
- **Datacenter IPs get captchas** whatever the browser looks like. For Cloudflare-protected sites a residential or mobile proxy matters more than any other setting.

![Create profile dialog](docs/images/en/profile-dialog.png)

The profile dialog has **Timezone** (IANA name, e.g. `Asia/Ho_Chi_Minh`) and **Locale** (e.g. `vi-VN`) fields; blank means follow the IP. **Check IP** resolves the exit IP through the proxy, compares it with Cloudflare, ipinfo and ip-api, and warns about country or timezone mismatches, datacenter IPs and proxies that leave over different IPv4/IPv6 addresses. Run from a profile (API or MCP `check_profile_ip`), it also shows the locale that profile keeps.

## Server mode and web panel

The server ships the API and the web panel; browsers run hidden. Suited to a VPS.

```bash
python -m src.server                     # http://127.0.0.1:8000
python -m src.server --host 0.0.0.0      # exposed: FOXPROFILE_API_TOKEN is required
```

Open `http://<host>:8000/` for the **web panel**: the profile table, filters and bulk actions; create, edit, launch and stop profiles, move cookies, and **view a profile's screen remotely**. Click on the screenshot and type to log in or solve a captcha even when the browser runs hidden on a server.

| Web panel | Remote screen view |
| --- | --- |
| ![Web panel](docs/images/en/panel.png) | ![Remote screen view](docs/images/en/panel-viewer.png) |

**Security:** when listening on anything but `127.0.0.1`, the server **refuses to start** without `FOXPROFILE_API_TOKEN` (24+ characters). The panel, the REST API and MCP share that token.

```bash
# Generate a random token
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

On a VPS, put the server behind an HTTPS reverse proxy (Caddy, Nginx) so the token is never sent in clear text. On a display-less Linux box, `FOXPROFILE_HEADLESS=virtual` (needs `xvfb`) runs browsers on a virtual display, which is harder to detect than plain headless.

Full deployment guide (Ubuntu, systemd, nginx, HTTPS): [docs/DEPLOY.md](docs/DEPLOY.md).

## Docker (single container)

The repository ships a `Dockerfile` and `docker-compose.yml` that run the server mode, Firefox, Xvfb and the noVNC helpers in one container. Everything that must survive a rebuild lives in `./data`.

```bash
git clone https://github.com/chienbm98/foxprofile.git
cd foxprofile
cp .env.example .env
printf 'FOXPROFILE_API_TOKEN=%s\n' \
  "$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')" >> .env
docker compose up -d --build
```

- Panel and API: `http://<host>:8000/`; shared WebSocket endpoint: `ws://<host>:9300/p/<profile>?token=<API token>`.
- `./data` holds `profiles.json`, the per-profile browser data, logs, `schema_version.json`, `runtime.json` and automatic backups. A new image that changes the runtime backs the profiles up and refuses to start instead of touching them.
- Set `PUID`/`PGID` to your host user (`id -u`, `id -g`) so files in `./data` stay writable. The compose file also sets `shm_size: 1g`, without which Firefox tabs crash on real pages.
- Tick **noVNC** on a profile and open `http://<host>:8000/p/<name>/vnc?token=<API token>` to watch it; The virtual screen size is derived from the profile's fingerprint (screen CSS size × devicePixelRatio); `FOXPROFILE_NOVNC_RESOLUTION` overrides it only when set explicitly.
- The WebSocket client contract (lock, 409 `profile_busy`, clean disconnect, CAPTCHA endpoints) is in [docs/WS.md](docs/WS.md).

The Docker image has not been built against a real daemon in this repository yet; the first `docker compose build` is the smoke test. [docs/DEPLOY.md](docs/DEPLOY.md) has the full sequence, the volume layout and the recovery steps.

## MCP: let AI agents drive the browser

FoxProfile ships an MCP server so Claude Code, Claude Desktop, Cursor, VS Code and others can manage profiles and act on pages: navigate, read, click, type, screenshot.

**Quickest:** click **Connect AI (MCP)** in the left sidebar of the web panel. It generates ready-to-paste configs for each AI app with your address and token.

![Connect AI (MCP)](docs/images/en/mcp-guide.png)

MCP is served over HTTP at `/mcp` on FoxProfile's own port, so it also works when FoxProfile runs on a VPS:

```bash
# Claude Code
claude mcp add --transport http foxprofile http://127.0.0.1:8000/mcp
# Server with a token:
claude mcp add --transport http foxprofile https://your-vps.example.com/mcp --header "Authorization: Bearer <token>"
```

```jsonc
// Cursor: ~/.cursor/mcp.json
{ "mcpServers": { "foxprofile": { "url": "http://127.0.0.1:8000/mcp" } } }
```

Claude Desktop only launches local MCP servers: use `foxprofile_mcp.py` on the same machine, or the `npx mcp-remote` bridge from another one. The Connect AI dialog generates both.

Then just ask, e.g. *"Open profile tiktok-us-02, go to tiktok.com and send me a screenshot"*.

| Group | Tools |
| --- | --- |
| Profiles | `list_profiles`, `get_profile`, `create_profile`, `update_profile`, `delete_profile`, `launch_profile`, `stop_profile`, `running_profiles` |
| Cookies & fingerprints | `export_cookies`, `import_cookies`, `get_fingerprint`, `reset_fingerprint`, `check_proxy`, `check_profile_ip`, `check_geo` |
| Page | `browser_navigate`, `browser_back`, `browser_snapshot`, `browser_get_text`, `browser_click`, `browser_click_at`, `browser_type`, `browser_keyboard`, `browser_press`, `browser_wait_for`, `browser_screenshot`, `browser_evaluate` |
| Tabs | `browser_tabs`, `browser_tab_new`, `browser_tab_select`, `browser_tab_close` |
| Shared session & CAPTCHA | `browser_get_ws`, `browser_ws_lock`, `browser_ws_unlock`, `browser_export_ws_state`, `browser_detect_captcha`, `browser_solve_captcha` |
`delete_profile` refuses a running profile, then removes its data directory and fingerprint with it — there is no undo. It is the only tool that destroys a whole account's data, so an agent has to name that profile explicitly. Only `http`, `https` and `about:blank` can be opened; `file://` and `about:config` are blocked.

## Chrome engine

Besides Camoufox (Firefox), a profile can run on the **Chrome** engine: a Chromium build with fingerprint spoofing patched in C++ ([fingerprint-chromium](https://github.com/adryfish/fingerprint-chromium), BSD-3 license). Pick it in **Engine** when creating a profile; it cannot be changed afterwards. The browser build (~140-190 MB depending on the OS, fetched from fingerprint-chromium's GitHub releases and verified by SHA-256) is downloaded in the background as soon as the first Chrome profile is created, or on launch if it is still missing; progress shows in the log. To fetch it ahead of time: `python -m chrome_engine fetch`.

Pick the OS of the machine running FoxProfile: a persona of another OS leaks the machine's fonts, and a Linux persona on Windows/macOS is refused because WebGL reveals the real GPU. Supported: Windows x64, macOS Apple Silicon, Linux x64 (fewer tests on real hardware so far). Details and test results (in Vietnamese): [chrome_engine/README.md](chrome_engine/README.md).

Known limitations:

- **Fonts come from the machine.** A persona of another OS shows the machine's fonts, which is why it should use the machine's OS. A macOS host also gives a Windows persona 0px overlay scrollbars.
- **A visible window reports the real monitor size.** fingerprint-chromium 148 ignores its screen-size switches, so profiles on one machine share that screen size; hidden (headless) browsers report 1920x1080.
- **No Widevine.** The build is based on ungoogled-chromium, so DRM video (streaming services) does not play, and a page can check for it.
- **It trails the current Chrome by a few versions.** FoxProfile pins fingerprint-chromium 148 because 150 crashes when a page draws emoji on a canvas.
- **WebRTC behind a proxy sends no UDP at all**, the same policy as the WebRTC Leak Prevent extension: no address leaks, but WebRTC calls only work through a TURN server over TCP.

## Cookies and fingerprints

![Cookies & fingerprint](docs/images/en/cookies.png)

Click the cookie button on a profile row to open **Cookies & fingerprint**. **The profile's browser must be stopped**: FoxProfile opens the profile headless to read and write cookies.

- Imported session cookies are given a one-year lifetime; otherwise the browser would discard them when it closes.
- "New fingerprint" deletes the stored fingerprint so the next launch presents a different device. Changing a profile's OS also regenerates it.

## Configuration

Everything is optional. To override defaults, copy `.env.example` to `.env`.

| Variable | Default | Meaning |
| --- | --- | --- |
| `FOXPROFILE_LANG` | `en` | UI language: `en` or `vi` |
| `FOXPROFILE_PROFILES_FILE` | `profiles.json` | Profile list file |
| `FOXPROFILE_DATA_DIR` | `camoufox_data` | Data directory, one subdirectory per profile |
| `FOXPROFILE_LOG_DIR` | `logs` | Log directory |
| `FOXPROFILE_LOG_LEVEL` | `INFO` | Log level |
| `FOXPROFILE_PROXY_TIMEOUT` | `10` | Proxy check timeout (seconds) |
| `FOXPROFILE_LAUNCH_TIMEOUT` | `90` | How long the API waits for a browser to finish launching (seconds) |
| `FOXPROFILE_HEADLESS` | `false` (`true` in server mode) | Hidden browsers: `true`, `false` or `virtual` (Linux + Xvfb) |
| `FOXPROFILE_RESTORE_TABS` | `true` | Reopen the tabs from the previous run |
| `FOXPROFILE_IDLE_RELEASE_MINUTES` | `60` | Initial idle-release timeout in minutes; `0` disables. A value saved from the panel or `PATCH /api/v1/settings` (`settings.json`) wins |
| `FOXPROFILE_API_TOKEN` | *(empty)* | Token for the API, web panel and MCP. Required when the API listens beyond `127.0.0.1` |
| `FOXPROFILE_API_HOST` | `127.0.0.1` | API host |
| `FOXPROFILE_API_PORT` | `8000` | API port |
| `FOXPROFILE_WS_MODE` | `1` in server mode, else empty | Serve profiles through the shared WebSocket launch server |
| `FOXPROFILE_WS_PORT` | `9300` | Public WebSocket gatekeeper port (`/p/<name>`) |
| `FOXPROFILE_PUBLIC_WS_HOST` | *(empty)* | Host name used in WebSocket URLs; empty uses the request's `Host` header |
| `FOXPROFILE_NOVNC_RESOLUTION` | derived from the fingerprint (`1280x800x24` fallback) | Xvfb screen size for profiles with noVNC enabled; set it only to override the derived size |
| `FOXPROFILE_TWOCAPTCHA_API_KEY` | *(empty)* | 2Captcha key for reCAPTCHA v2/v3 and CutCaptcha solving |

### Profile fields

These live in `profiles.json` and are set at creation or with `PATCH /profiles/{name}`; they are not environment variables.

| Field | Default | Meaning |
| --- | --- | --- |
| `engine` | `camoufox` | `camoufox` (Firefox) or `chrome` (Chromium); fixed once the profile is created |
| `os_type` | `windows` | Device persona the fingerprint is generated for |
| `proxy` | *(blank)* | Per-profile proxy; blank means a direct connection |
| `timezone`, `locale` | *(blank)* | Pinned values; blank follows the proxy's exit IP |
| `novnc` | `false` | Serve the browser over noVNC (needs `FOXPROFILE_HEADLESS=virtual`) |
| `captcha` | `false` | Add `playwright-captcha` to the launch and enable the CAPTCHA endpoints |
| `click_stealth` | `false` | Launch Camoufox with `forceScopeAccess` so challenge clicks can read closed shadow roots |

**`click_stealth`** is Camoufox-only and off by default; the panel disables it for Chrome profiles. With it on, the runner adds `forceScopeAccess=True` and `i_know_what_im_doing=True` to the launch options, so `page.evaluate` runs in the system principal and can reach a closed shadow root (`Element.shadowRootUnl`); that is what lets the built-in Cloudflare click reach a Turnstile checkbox. The trade-off: `evaluate` is a public REST and MCP action, so this gives callers more power inside the page. Enable it per profile, and only where you trust the callers. It is a launch option: restart the profile's browser for a change to apply. It does not stack with `captcha`; when `captcha` is on, Cloudflare is handled by `playwright-captcha` and the built-in click stays out of the way (two owners of the same checkbox reset each other).

### Proxy format

`host:port`, `http://host:port`, `https://...`, `socks4://...`, `socks5://...`, optionally with `user:pass@`. The provider format `host:port:user:pass` works too. Blank means a direct connection.

### Data layout

```text
profiles.json                                  profile list (name, engine, proxy, OS, timezone, locale)
camoufox_data/<profile>/                       browser data: cookies, history, localStorage
camoufox_data/<profile>/fingerprint.json       device fingerprint (Camoufox engine)
camoufox_data/<profile>/chrome_persona.json    device fingerprint (Chrome engine)
camoufox_data/<profile>/tabs.json              tabs to reopen on next launch
schema_version.json                            on-disk data schema ({"version": 2})
runtime.json                                   runtime versions that last opened the data
backups/profiles-<timestamp>/                  automatic backup made before refusing to start
logs/foxprofile_YYYYMMDD.log                   daily log
```

In the Docker deployment the same layout lives under `/data`: `profiles.json`,
`profiles/<profile>/`, `logs/`, `schema_version.json`, `runtime.json` and
`backups/`.

> [!WARNING]
> `camoufox_data/` holds the login cookies of every account. Never commit or share it.

## REST API

Prefix `/api/v1`. The full reference is at `/docs` while the app is running.

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/health` | Health check |
| `GET` / `POST` | `/profiles` | List / create profiles |
| `GET` / `PATCH` / `DELETE` | `/profiles/{name}` | Read / update / delete a profile (`engine` cannot change) |
| `GET` | `/profiles/{name}/data-dir` | Path of the profile's data directory |
| `POST` | `/profiles/{name}/export` | Export a profile to ZIP |
| `POST` | `/profiles/import` | Import a profile from ZIP |
| `GET` | `/profiles/{name}/cookies?format=json\|netscape` | Export cookies |
| `POST` | `/profiles/{name}/cookies` | Import cookies (`{"content": "<JSON or cookies.txt>"}`) |
| `GET` / `DELETE` | `/profiles/{name}/fingerprint` | Show / generate a new fingerprint |
| `GET` | `/profiles/{name}/ip-check` | Where Cloudflare/ipinfo/ip-api place the profile's exit IP, with mismatch warnings |
| `GET` | `/browser` | Running profiles |
| `GET` | `/browser/{name}/status` | Whether the profile is running |
| `POST` | `/browser/{name}/launch` | Launch and wait until ready or failed (409 if already running or busy) |
| `POST` | `/browser/{name}/stop` | Stop |
| `GET` | `/browser/{name}/ws` | Shared WebSocket endpoint `{name,url,locked}` (404 when not running or not in WS mode) |
| `POST` / `DELETE` | `/browser/{name}/ws-lock` | Take / release the exclusive lock (`{name,locked}`); page actions answer 409 while locked |
| `GET` | `/browser/{name}/ws-state` | Export the storage state (cookies + localStorage) for a manual backup |
| `POST` | `/browser/{name}/page/detect-captcha` · `solve-captcha` | Detect / solve a CAPTCHA in the active tab |
| `POST` | `/proxy/check` | Check a proxy |
| `POST` | `/proxy/geo-check` | Same as `ip-check` for an unsaved `{proxy, timezone, locale}` |
| `POST` | `/browser/{name}/page/navigate` · `back` | Open a URL in the active tab, go back |
| `GET` | `/browser/{name}/page/snapshot` · `text` | Accessibility tree of the page (for picking selectors), page text |
| `POST` | `/browser/{name}/page/click` · `type` · `press` · `wait` | Click, type, press a key, wait for an element (Playwright selectors) |
| `POST` | `/browser/{name}/page/click-at` · `keyboard` | Click at coordinates, type into the focused element |
| `POST` | `/browser/{name}/page/scroll` | Scroll the active tab (`dx`/`dy` in CSS pixels; optional `x`/`y` move the pointer first, so the wheel hits the container under it) |
| `GET` | `/browser/{name}/page/screenshot` | PNG or JPEG of the tab (`?format=jpeg&quality=75`; `?format=json` for base64; ETag/304; CSS-sized, so `click-at` maps 1:1) |
| `POST` | `/browser/{name}/page/evaluate` | Run JavaScript |
| `GET` / `POST` | `/browser/{name}/page/tabs` | List tabs / open a new tab |
| `POST` / `DELETE` | `/browser/{name}/page/tabs/{index}/select` · `/page/tabs/{index}` | Select / close a tab |
| `GET` | `/mcp/setup?base_url=...` | MCP configs for each AI app (used by the Connect AI dialog) |

With `FOXPROFILE_API_TOKEN` set, every request except `/health` and `/info` needs `Authorization: Bearer <token>`.

Examples:

```bash
# Create a macOS profile with a proxy. Add "engine": "chrome" for the Chrome engine (default "camoufox").
curl -X POST http://127.0.0.1:8000/api/v1/profiles \
  -H "Content-Type: application/json" \
  -d '{"name": "tiktok-us-02", "os_type": "macos", "proxy": "socks5://user:pass@203.0.113.10:1080"}'

# Launch. Returns 200 once running, 502 with the reason on failure.
# Add ?wait=false to return immediately (202).
curl -X POST http://127.0.0.1:8000/api/v1/browser/tiktok-us-02/launch

# Export cookies as cookies.txt
curl "http://127.0.0.1:8000/api/v1/profiles/tiktok-us-02/cookies?format=netscape" -o cookies.txt
```

### Bot challenges on navigate

`POST /api/v1/browser/{name}/page/navigate` takes an optional `handle_challenge` (default `false`). With `true`, once `goto` settles FoxProfile classifies the page from its HTML, response headers and status, then waits for that vendor's challenge to clear, for at most 45 seconds. The response keeps `url` and `title` and adds one key:

```json
{
  "url": "https://example.com/",
  "title": "Example",
  "challenge": {
    "type": "cloudflare-interstitial",
    "resolution": "ok",
    "solved": [],
    "reason": ""
  }
}
```

Without the parameter the body is exactly what it was before. `challenge` is present even when nothing was detected (`type: "none"`, `resolution: "ok"`), so a caller only tests one key. When a GeeTest marker is found but cannot be solved, `type` is still `"none"` while `resolution` is not `ok`; clients should decide on `resolution`. `solved` lists page widgets solved on the way; it stays empty for now (a successful solve only shows in `resolution`) and is filled in a later batch. `reason` carries a short text only when the result is a downgrade, such as `cloudflare-wall`.

| `resolution` | Meaning |
| --- | --- |
| `ok` | No challenge, or it cleared |
| `timeout` | The 45-second budget ran out; the request returns this instead of raising |
| `blocked` | A waiter or solver reported success but the page still shows a wall, or there is no waiter/solver for that type |
| `captcha-required` | Needs a person or a solver |
| `ip-blocked` | The site refused outright; change the IP or proxy |

This batch waits out Cloudflare interstitials, Imperva, Akamai, DDoS-Guard, AWS WAF, DataDome and Anubis, and the Cloudflare four-stage click chain needs `click_stealth` on the profile; with it off the wait still runs but no click is attempted. It also drives the page-embedded widgets it can trigger: a standalone Turnstile widget (waits for the token; with `click_stealth` on it clicks at most three times and, like the source, never sends keyboard input), ALTCHA (calls the widget's own `verify()`; the local ALTCHA v1 PoW lives in `pow/` and is never injected into the live page), Friendly Captcha (v2 calls `start()`; v1 needs the native library and degrades to `captcha-required` without it; point `FOXPROFILE_POW_LIB` at it, and the older name `FOXPROFILE_POWSOLVE_LIB` is still read as a fallback) and CAP (`cap-widget`: `solve()` first, otherwise a coordinate click on the shadow-DOM trigger). A solver only triggers the widget and never writes the hidden input. hCaptcha, reCAPTCHA and DuckDuckGo still answer `captcha-required` straight away; those arrive in a later batch.

Two more widgets are solved, with narrower support:

| Widget | How it is reached | Supported form and limits |
| --- | --- | --- |
| GeeTest | Not a separate `ChallengeType`: when detection says `none`, a cheap HTML prefilter (`geetest` / `gt_container` / `initGeetest`, case-insensitive) decides whether the page is touched at all; otherwise the page's own widget is driven and the result goes through the same final wall check | v4 slider only. v3 goes through the screenshot notch fallback; click-select, icon-select and invisible modes are not supported. Widgets inside an iframe are not handled. |
| Shumei | `DEFAULT_SOLVERS["shumei"]`, next to the other page-embedded widgets | Only `mode-spatial_select` with a "smallest + single colour" prompt; every other mode answers `captcha-required` immediately. Widgets inside an iframe are not handled. |

Both analyse the challenge screenshot offline, so `Pillow` is now a runtime dependency; no external solving service is called. The final wall check still runs after either solver reports `ok`, so a page that is still a wall ends as `blocked`.

The 45 seconds start after `goto`, so a slow page adds to the total. This action alone gets a 90-second page-action timeout (all other actions keep 60); a request still outliving it ends as a 504 instead of returning a `challenge`. MCP's `browser_navigate(profile, url)` does not expose `handle_challenge` yet.

For the full capability matrix, the per-vendor pass criteria, the optional PoW library and a troubleshooting order, see [docs/CHALLENGE.md](docs/CHALLENGE.md) (Chinese).

```bash
# Wait out a challenge instead of getting the wall page
curl -X POST http://127.0.0.1:8000/api/v1/browser/tiktok-us-02/page/navigate \
  -H "Content-Type: application/json" \
  -d '{"url": "https://example.com/", "handle_challenge": true}'
```

## Development

```bash
pip install -r requirements-dev.txt
ruff check src tests chrome_engine
ruff format --check src tests chrome_engine
pytest                  # real-browser tests skip unless the browsers are fetched
```

Project layout, code conventions and the PR process are in [CONTRIBUTING.md](CONTRIBUTING.md) (Vietnamese; issues and PRs in English are welcome). UI changes follow [DESIGN.md](DESIGN.md) and touch the web panel. Release notes: [CHANGELOG.md](CHANGELOG.md).

## Contributing

Contributions of all kinds are welcome: bug reports, feature ideas, docs, translations and code.

- Bugs and ideas: open an [issue](https://github.com/chienbm98/foxprofile/issues/new/choose) from a template.
- Code: read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request.
- Security issues: **do not** open a public issue, see [SECURITY.md](SECURITY.md).
- Everyone taking part is expected to follow the [Code of Conduct](CODE_OF_CONDUCT.md).

If FoxProfile is useful to you, consider giving it a ⭐ on GitHub.

## Responsible use

Anti-detect browsers are legitimate tools for privacy, web testing and agencies managing client accounts. Running multiple accounts on one platform may still violate the terms of Facebook, TikTok, Google, Shopee and others. You are responsible for how you use this software.

## License

Released under the [MIT License](LICENSE). Copyright (c) 2026 chienbm98.

## Acknowledgements

- The [Camoufox](https://github.com/daijro/camoufox) browser by daijro.
- [fingerprint-chromium](https://github.com/adryfish/fingerprint-chromium) by adryfish for the Chrome engine (BSD-3).
- The [Be Vietnam Pro](https://github.com/bettergui/BeVietnamPro) and [JetBrains Mono](https://github.com/JetBrains/JetBrainsMono) fonts, SIL Open Font License (`src/assets/fonts/`).
