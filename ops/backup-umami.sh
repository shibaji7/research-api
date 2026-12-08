#!/usr/bin/env bash
# Dump the analytics database (Umami / Postgres) to /srv/backups, keep the last 14 days.
# Run nightly by cron (installed by ops/bootstrap.sh). Restore:
#   gunzip -c /srv/backups/umami-YYYY-MM-DD.sql.gz | docker compose exec -T umami-db psql -U umami umami
set -euo pipefail
trap 'echo "$(basename "$0"): failed at line $LINENO: $BASH_COMMAND" >&2' ERR

RA_DIR=${RA_DIR:-/srv/research-api}
OUT=${BACKUP_DIR:-/srv/backups}
KEEP_DAYS=${KEEP_DAYS:-14}
cd "$RA_DIR"
mkdir -p "$OUT"
f="$OUT/umami-$(date -u +%F).sql.gz"
docker compose exec -T umami-db pg_dump -U umami --no-owner umami | gzip > "$f.tmp"
mv "$f.tmp" "$f"
find "$OUT" -name 'umami-*.sql.gz' -mtime "+$KEEP_DAYS" -delete
echo "$(date -u +%FT%TZ) backup $f ($(du -h "$f" | cut -f1))"
