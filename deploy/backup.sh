#!/bin/sh

set -eu

project_dir="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
backup_dir="${BACKUP_DIR:-/var/backups/cipdhelpforum}"
timestamp="$(date -u +%Y%m%dT%H%M%SZ)-$$"
database_tmp="$backup_dir/.database-$timestamp.dump.tmp"
media_tmp="$backup_dir/.media-$timestamp.tar.gz.tmp"

umask 077
mkdir -p "$backup_dir"
trap 'rm -f "$database_tmp" "$media_tmp"' EXIT
cd "$project_dir"

docker compose exec -T db sh -ec \
  'pg_dump -Fc --no-owner --no-acl -U "$POSTGRES_USER" "$POSTGRES_DB"' \
  > "$database_tmp"
mv "$database_tmp" "$backup_dir/database-$timestamp.dump"

if [ "${BACKUP_MEDIA:-0}" = "1" ]; then
  docker compose exec -T web tar -C /app/media -czf - . \
    > "$media_tmp"
  mv "$media_tmp" "$backup_dir/media-$timestamp.tar.gz"
  find "$backup_dir" -type f -name 'media-*.tar.gz' ! -name "media-$timestamp.tar.gz" -delete
fi

find "$backup_dir" -type f -name 'database-*.dump' -mtime +14 -delete
