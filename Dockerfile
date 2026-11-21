# FoxProfile server in one container: FastAPI + web panel, Camoufox/Firefox,
# Xvfb and the per-profile noVNC helpers. Persistent state lives in /data.
#
# Build with `docker compose build`; the entrypoint drops to the `fox` user.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    XDG_CACHE_HOME=/opt/cache \
    FOXPROFILE_PROFILES_FILE=/data/profiles.json \
    FOXPROFILE_DATA_DIR=/data/profiles \
    FOXPROFILE_LOG_DIR=/data/logs \
    FOXPROFILE_API_HOST=0.0.0.0 \
    FOXPROFILE_WS_MODE=1 \
    FOXPROFILE_HEADLESS=virtual

# Xvfb/noVNC stack, the GTK/DBus/audio libraries Firefox links against, and
# gosu for the entrypoint. Chromium is NOT installed from apt: the Chrome engine
# downloads fingerprint-chromium at run time into XDG_CACHE_HOME.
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
    && rm -rf /var/lib/apt/lists/*

# Fixed runtime user; the entrypoint renumbers it from PUID/PGID at start.
RUN groupadd --gid 1000 fox \
    && useradd --uid 1000 --gid 1000 --create-home --home-dir /home/fox \
        --shell /bin/bash fox

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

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
