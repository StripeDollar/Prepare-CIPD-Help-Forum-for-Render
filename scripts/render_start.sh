#!/bin/sh

set -e

python manage.py collectstatic --noinput

exec gunicorn config.wsgi:application \
  --bind "0.0.0.0:${PORT:-10000}" \
  --workers "${WEB_CONCURRENCY:-3}" \
  --access-logfile - \
  --error-logfile -
