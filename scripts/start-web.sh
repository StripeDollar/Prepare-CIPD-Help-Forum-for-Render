#!/bin/sh

set -eu

case "${DJANGO_SECRET_KEY:-}" in
  ""|unsafe-development-key-change-before-production|replace-*)
    echo "Set a unique DJANGO_SECRET_KEY in .env before starting the production stack." >&2
    exit 1
    ;;
esac

case "$(printf '%s' "${DJANGO_DEBUG:-0}" | tr '[:upper:]' '[:lower:]')" in
  1|true|yes|on)
    echo "DJANGO_DEBUG must be disabled for the production Compose stack." >&2
    exit 1
    ;;
esac

python manage.py migrate --noinput
python manage.py seed_catalogue
python manage.py collectstatic --noinput

exec gunicorn config.wsgi:application \
  --bind 0.0.0.0:8000 \
  --workers "${WEB_CONCURRENCY:-2}" \
  --timeout "${GUNICORN_TIMEOUT:-120}" \
  --access-logfile - \
  --error-logfile -
