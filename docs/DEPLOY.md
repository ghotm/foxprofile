# Deploying FoxProfile on a server

Two supported deployments:

- **Docker, one container** — the simplest way to run the server mode on a home
  server or a VPS. It packages the API, the web panel, Camoufox/Firefox, Xvfb
  and the noVNC helpers. Start here.
- **Bare metal with systemd + nginx** — a traditional Linux install, described
  in the second half of this page.

Both expose the same REST API and MCP endpoint, require an API token as soon as
the API leaves `127.0.0.1`, and keep all profile data in one directory that must
survive upgrades. The WebSocket client contract is in [WS.md](WS.md).

## Docker (single container)

The repository ships `Dockerfile`, `docker-compose.yml`, `docker/entrypoint.sh`
and `.dockerignore`. The image runs `python -m src.server` with
`FOXPROFILE_HEADLESS=virtual` and the shared WebSocket mode enabled.

> [!IMPORTANT]
> This Docker image has **not been built or run against a real Docker daemon**
> in this repository. Treat the first build as a smoke test: after
> `docker compose build`, check `docker compose ps`, `/api/v1/health`, the web
> panel and one profile launched both from the panel and over WebSocket (see
> [WS.md](WS.md)). Report anything that fails.

### 1. Configure and start

```bash
git clone https://github.com/chienbm98/foxprofile.git
cd foxprofile

cp .env.example .env
printf 'FOXPROFILE_API_TOKEN=%s\n' \
  "$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')" >> .env
chmod 600 .env
```

Compose refuses to start without `FOXPROFILE_API_TOKEN`; the API itself also
requires at least 24 characters. `.env` is git-ignored, never commit it.

```bash
docker compose up -d --build
docker compose ps
docker compose logs -f foxprofile
```

Published ports:

| Port | Purpose |
| --- | --- |
| `8000` | Web panel, REST API, MCP (`/mcp`) |
| `9300` | WebSocket gatekeeper for shared browser profiles (`/p/<name>`) |

The panel is at `http://<host>:8000/`. The API is under `/api/v1`, its Swagger
page at `/docs`.

### 2. What lives in the volume

`docker-compose.yml` bind-mounts `./data` to `/data`. Everything that must
survive a rebuild is there:

```text
data/profiles.json                    flat {name: profile} map
data/settings.json                    panel/REST settings (idle release timeout)
data/profiles/<name>/                 browser data for one profile: cookies, history, fingerprint
data/logs/                            daily log files
data/schema_version.json              {"version": 2}: on-disk data schema
data/runtime.json                     Python/Camoufox/Playwright/Chrome versions that last opened the data
data/backups/profiles-<timestamp>/    copy made before the server refuses to start
```

`schema_version.json` is deliberately separate from `profiles.json`.
`profiles.json` is a flat `{name: profile}` map, so a version key inside it would
be loaded as a profile called `schema_version`.

Never delete a directory under `data/profiles/` to solve a problem: it holds the
account's cookies, logins and fingerprint.

### 3. Rebuilding onto an existing data directory

`docker compose up -d --build` builds a new image but keeps the bind mount. On
startup the server:

1. Fills fields added by a newer schema (`novnc`, `captcha`) with `false` on old
   profiles. The migration is idempotent and leaves every existing value alone.
2. Compares `data/runtime.json` with the Python, Camoufox, Playwright and Chrome
   versions of the new image.

When a version differs (including a downgrade), the server **copies the profile
directories to `data/backups/profiles-<YYYYmmdd-HHMMSS>/` and refuses to
start**. It never deletes or recreates a profile silently. The log names the
changed package and the backup path:

```bash
docker compose logs foxprofile
# ... The profiles were backed up to /data/backups/profiles-20261121-141700;
# delete /data/runtime.json only after reviewing that backup.
```

After checking the backup, let the next start accept the current runtime:

```bash
docker compose stop foxprofile    # stop the restart loop before changing the volume
ls -n data/backups
sudo rm data/runtime.json      # use sudo only when the files are owned by PUID
docker compose up -d
```

Each failed start makes another timestamped backup, so stop the container first;
do not let `restart: unless-stopped` retry while you inspect the volume. Inside
the container the same file is `/data/runtime.json`.

Removing `runtime.json` only forgets the version record; it does not touch any
profile. If you later roll back to the old image, the same check runs again and
makes a second backup instead of guessing.

### 4. File ownership (`PUID` / `PGID`)

The entrypoint starts as root, renumbers the `fox` user to `PUID`/`PGID`, runs
`chown -R fox:fox /data`, then drops privileges with `gosu`. This keeps files
created in the volume writable by your host user.

```bash
id -u          # your UID, e.g. 1000
id -g          # your GID, e.g. 1000
ls -n data     # numeric owner of the existing volume
```

Set the values in `.env` (defaults are `1000`/`1000`):

```dotenv
PUID=1000
PGID=1000
```

If you start the container with `docker run --user ...`, `/data` must already be
writable by that user; the entrypoint cannot renumber an unprivileged container.

### 5. Why the compose file sets `shm_size: 1g`

Docker gives `/dev/shm` 64 MB by default. Firefox and Chromium content processes
run out of shared memory on real pages and the tab crashes. `shm_size: 1g`
avoids it. Do not remove this setting when adapting the compose file.

The image also installs `dbus-x11` (Firefox warns and loses some desktop
integration without a session bus) and `fonts-noto-cjk`. Without the CJK fonts,
Chinese, Japanese and Korean pages show empty boxes in noVNC, which makes the
remote view useless for those sites.

### 6. noVNC and shared WebSockets

- **noVNC** is per profile and off by default. Tick **noVNC** when creating or
  editing a profile, restart it, then open
  `http://<host>:8000/p/<name>/vnc?token=<API token>`.
  The virtual screen size is derived from the profile's fingerprint (screen CSS
  size × devicePixelRatio), so the browser window is never cropped;
  `FOXPROFILE_NOVNC_RESOLUTION` overrides it only when set explicitly (fallback
  `1280x800x24`). noVNC needs `HEADLESS=virtual`, which the image already sets.
- **Shared WebSockets** are served on port `9300`. Get the exact URL from
  `GET /api/v1/browser/{name}/ws` and follow [WS.md](WS.md) for the client
  lifecycle rules (do not close the shared context, leaving a `with` block is a
  normal disconnect, and so on).
- The generated WebSocket URL is plain `ws://`. Keep port `9300` on a trusted
  network or VPN, or terminate TLS in front of it yourself.
- **Idle release** stops a profile after 60 minutes without a WebSocket client
  or noVNC viewer (graceful stop, cookies written). Change it in the panel,
  with `FOXPROFILE_IDLE_RELEASE_MINUTES`, or `PATCH /api/v1/settings`; the
  saved choice is `/data/settings.json` and `0` disables it.

### 7. Self-check

```bash
curl -fsS http://192.0.2.10:8000/api/v1/health
curl -fsS http://192.0.2.10:8000/api/v1/info
```

Then open the panel, create a profile, launch it, and confirm that
`GET /api/v1/browser/<name>/ws` returns a URL. `192.0.2.10` is the RFC 5737
documentation address used throughout this repository; replace it with your
server.

## Bare metal on Ubuntu 24.04 (systemd + nginx)

Run FoxProfile in server mode behind nginx with HTTPS, under a dedicated system
user. Port 8000 listens on `127.0.0.1` only; every outside request goes through
nginx and needs the API token.

### 1. System packages and a dedicated user

```bash
apt-get update
apt-get install -y git python3-venv xvfb x11vnc libgtk-3-0t64 libx11-xcb1 libasound2t64 \
  libdbus-glib-1-2 fonts-noto-cjk certbot python3-certbot-nginx
useradd --system --create-home --home-dir /opt/foxprofile --shell /usr/sbin/nologin foxprofile
```

`x11vnc` is only needed for noVNC; `fonts-noto-cjk` prevents Chinese,
Japanese and Korean pages from rendering as empty boxes in the remote view.
`websockify` comes from `requirements.txt`.

On Ubuntu 22.04 use `libgtk-3-0` and `libasound2` (without the `t64` suffix).

### 2. Code, dependencies, browser

```bash
runuser -u foxprofile -- bash -c '
cd /opt/foxprofile
git clone https://github.com/chienbm98/foxprofile.git app
cd app
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m camoufox fetch
'
```

### 3. Configuration

```bash
TOKEN=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")
cat > /opt/foxprofile/app/.env <<EOF
FOXPROFILE_API_TOKEN=$TOKEN
FOXPROFILE_HEADLESS=virtual
FOXPROFILE_API_HOST=127.0.0.1
FOXPROFILE_API_PORT=8000
FOXPROFILE_IDLE_RELEASE_MINUTES=60
EOF
chown foxprofile:foxprofile /opt/foxprofile/app/.env && chmod 600 /opt/foxprofile/app/.env
chmod 750 /opt/foxprofile
echo "Token: $TOKEN"   # keep it in a password manager
```

`FOXPROFILE_IDLE_RELEASE_MINUTES` (default `60`, `0` disables) is only the
initial value. Changing **Idle release** in the panel, or `PATCH
/api/v1/settings`, writes `settings.json` next to `profiles.json`; in the
container that path is `/data/settings.json`, so the choice survives a rebuild.
Stopping a profile this way is the same graceful path as the Stop button:
cookies and open tabs are written to disk.

### 4. Service

```bash
cp deploy/foxprofile.service /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now foxprofile
curl -s http://127.0.0.1:8000/api/v1/info    # "headless":"virtual", "auth_required":true
```

### 5. nginx + HTTPS

See [deploy/nginx-foxprofile.conf](../deploy/nginx-foxprofile.conf). If the
machine already serves another site, add only the new site file, run `nginx -t`
before reloading, and do not enable a firewall before checking which services
are already running.

Check:

```bash
curl -s -o /dev/null -w "%{http_code}\n" https://<domain>/                  # 200
curl -s -o /dev/null -w "%{http_code}\n" https://<domain>/api/v1/profiles   # 401
curl -s -m 5 http://<ip>:8000/ || echo "8000 is closed to the Internet (correct)"
```

### Updating

```bash
runuser -u foxprofile -- git -C /opt/foxprofile/app pull
systemctl restart foxprofile
```

Running `git` as root inside the `foxprofile` user's directory is refused
("dubious ownership"), so always use `runuser`.

## A note about the VPS IP

A VPS IP belongs to a datacenter range. Cloudflare and many other sites notice
this, so even with a clean fingerprint and a timezone that matches the IP,
Turnstile often shows a checkbox instead of passing automatically. Profiles on a
VPS should use a residential or mobile proxy; **Check IP** in the profile dialog
warns when an IP is labelled datacenter/hosting.
