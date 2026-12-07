#!/bin/sh

set -eu

# Correct ownership of mounted data directories, then run the app unprivileged.
if [ "$(id -u)" = "0" ]; then
    media_root="${DJANGO_MEDIA_ROOT:-/app/media}"
    static_root="/app/staticfiles"
    mkdir -p "$media_root" "$static_root"
    chown app:app "$media_root" "$static_root"
    exec gosu app "$@"
fi

exec "$@"
