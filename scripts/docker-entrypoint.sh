#!/bin/sh

set -eu

# Render attaches persistent disks after the image is built. Correct ownership
# at runtime, then run the web process without root privileges.
if [ "$(id -u)" = "0" ]; then
    media_root="${DJANGO_MEDIA_ROOT:-/app/media}"
    static_root="${DJANGO_STATIC_ROOT:-/app/staticfiles}"
    mkdir -p "$media_root" "$static_root"
    chown -R app:app "$media_root" "$static_root"
    exec gosu app "$@"
fi

exec "$@"
