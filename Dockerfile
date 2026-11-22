# FoxProfile server in one container: FastAPI + web panel, Camoufox/Firefox,
# Xvfb and the per-profile noVNC helpers. Persistent state lives in /data.
#
# Build with `docker compose build`; the entrypoint drops to the `fox` user.
# The distribution is pinned so the Debian package names below stay stable;
# `python:3.12-slim` would follow trixie and rename several of them (t64).
FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    XDG_CACHE_HOME=/opt/cache \
    FOXPROFILE_PROFILES_FILE=/data/profiles.json \
    FOXPROFILE_SETTINGS_FILE=/data/settings.json \
    FOXPROFILE_DATA_DIR=/data/profiles \
    FOXPROFILE_LOG_DIR=/data/logs \
    FOXPROFILE_API_HOST=0.0.0.0 \
    FOXPROFILE_WS_MODE=1 \
    FOXPROFILE_HEADLESS=virtual

# Xvfb/noVNC stack, the GTK/DBus/audio libraries Firefox links against, and
# gosu for the entrypoint. Chromium is NOT installed from apt: the Chrome engine
# downloads fingerprint-chromium at run time into XDG_CACHE_HOME.
#
# The shared libraries are the ones Camoufox's own CI container installs.
# libx11-xcb1 and libxtst6 are NOT pulled in by libgtk-3-0's dependencies, but
# libxul records libX11-xcb.so.1 and libXtst.so.6 as NEEDED, so without them the
# browser dies on launch with "cannot open shared object file".
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        xvfb \
        x11vnc \
        openbox \
        dbus-x11 \
        fonts-noto-cjk \
        curl \
        ca-certificates \
        git \
        gosu \
        passwd \
        libgtk-3-0 \
        libdbus-glib-1-2 \
        libxt6 \
        libasound2 \
        libx11-xcb1 \
        libxtst6 \
        libxi6 \
        libxrandr2 \
        libdbus-1-3 \
        libpci3 \
        libegl1 \
        libgl1 \
        libgl1-mesa-dri \
    && rm -rf /var/lib/apt/lists/*

# Fixed runtime user; the entrypoint renumbers it from PUID/PGID at start.
RUN groupadd --gid 1000 fox \
    && useradd --uid 1000 --gid 1000 --create-home --home-dir /home/fox \
        --shell /bin/bash fox

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# playwright-captcha writes its solver scripts into the installed package's
# addon/scripts/ at launch; the image installs as root but the entrypoint runs
# as fox (or PUID/PGID), so that directory must be world-writable. a+rwX rather
# than chown keeps it working after the entrypoint renumbers the user.
RUN python -c "import playwright_captcha,os;print(os.path.dirname(playwright_captcha.__file__))" > /tmp/pc_path \
    && chmod -R a+rwX "$(cat /tmp/pc_path)" && rm /tmp/pc_path

# Fetch the Camoufox browser at build time so a fresh container can launch
# without network access. Camoufox rewrites version metadata in this cache at
# run time, so it must be owned by the runtime user.
RUN python -m camoufox fetch \
    && chown -R fox:fox /opt/cache

COPY src ./src
COPY chrome_engine ./chrome_engine
COPY foxprofile_mcp.py ./
COPY pyproject.toml ./

RUN mkdir -p /data \
    && chown fox:fox /data

COPY docker/entrypoint.sh /usr/local/bin/foxprofile-entrypoint.sh
RUN chmod 755 /usr/local/bin/foxprofile-entrypoint.sh

VOLUME ["/data"]
EXPOSE 8000 9300
ENTRYPOINT ["/usr/local/bin/foxprofile-entrypoint.sh"]
CMD ["python", "-m", "src.server"]
