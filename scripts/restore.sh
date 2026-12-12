#!/bin/sh

# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (scripts/restore.sh)
#   Purpose   : Restores a verified backup (stops app services during restore).
#   Data flow : DF-0 (operations)
#   Input     : backup directory
#   Output    : restored DB/buckets
#   Used by   : make restore
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
# Restores a backup created by scripts/backup.sh. Stops application services during the restore.
# Usage: ./scripts/restore.sh backups/20261201T120000Z
set -eu
SRC="${1:?usage: restore.sh <backup-dir>}"
COMPOSE="docker compose -f docker-compose.yml -f ${COMPOSE_OVERRIDE:-docker-compose.dev.yml}"
envval() { sed -n "s/^$1=//p" .env | tail -1 | sed "s/^[\"']//; s/[\"']$//"; }
POSTGRES_DB=$(envval POSTGRES_DB); POSTGRES_USER=$(envval POSTGRES_USER)
S3_BUCKET_REPORTS=$(envval S3_BUCKET_REPORTS); S3_BUCKET_DOCUMENTS=$(envval S3_BUCKET_DOCUMENTS)

(cd "$SRC" && (sha256sum -c SHA256SUMS 2>/dev/null || shasum -a 256 -c SHA256SUMS)) || { echo "checksum mismatch"; exit 1; }
printf "This will OVERWRITE database %s and the report/document buckets. Type 'restore' to continue: " "$POSTGRES_DB"
read -r answer
[ "$answer" = "restore" ] || { echo "aborted"; exit 1; }

$COMPOSE stop api worker scheduler
$COMPOSE exec -T postgres pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --no-owner < "$SRC/postgres.dump"
for bucket in "${S3_BUCKET_REPORTS:-pmij-reports}" "${S3_BUCKET_DOCUMENTS:-pmij-documents}"; do
  [ -f "$SRC/$bucket.tar" ] || continue
  $COMPOSE exec -T -e HOME=/tmp minio sh -c "
    rm -rf /tmp/rs && mkdir -p /tmp/rs && tar -C /tmp/rs -xf - &&
    mc alias set local http://127.0.0.1:9000 \"\$MINIO_ROOT_USER\" \"\$MINIO_ROOT_PASSWORD\" >/dev/null &&
    mc mirror --overwrite --quiet /tmp/rs/$bucket local/$bucket" < "$SRC/$bucket.tar"
done
$COMPOSE start api worker scheduler
echo "Restore complete"
