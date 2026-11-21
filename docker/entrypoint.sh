#!/usr/bin/env bash
# Match the runtime user to the host's PUID/PGID, fix /data ownership, then
# replace this shell with the server so signals reach it (and its runners).
set -euo pipefail

PUID="${PUID:-1000}"
PGID="${PGID:-1000}"

if [[ "$(id -u)" -eq 0 ]]; then
    current_uid="$(id -u fox)"
    current_gid="$(id -g fox)"
    renumbered=0

    if [[ "$PGID" != "$current_gid" ]]; then
        groupmod -o -g "$PGID" fox
        renumbered=1
    fi
    if [[ "$PUID" != "$current_uid" ]]; then
        usermod -o -u "$PUID" fox
        renumbered=1
    fi

    mkdir -p /data
    chown -R fox:fox /data
    if [[ "$renumbered" -eq 1 ]]; then
        # The build-time cache and home still carry the old numeric owner.
        chown -R fox:fox /opt/cache /home/fox
    fi

    exec gosu fox "$@"
fi

# Started as an unprivileged user (docker run --user): /data must already be
# writable by that user, and there is nothing to renumber.
exec "$@"
