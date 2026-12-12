#!/bin/sh

# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (scripts/backup.sh)
#   Purpose   : Backs up PostgreSQL and object storage buckets with checksums.
#   Data flow : DF-0 (operations)
#   Input     : .env, running stack
#   Output    : backups/<timestamp>/
#   Used by   : make backup
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
# Backs up PostgreSQL (custom-format dump) and the MinIO buckets into ./backups/<UTC timestamp>/.
# Usage: ./scripts/backup.sh            (uses docker-compose.yml + COMPOSE_OVERRIDE, default dev override)
set -eu
COMPOSE="docker compose -f docker-compose.yml -f ${COMPOSE_OVERRIDE:-docker-compose.dev.yml}"
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
DEST="backups/$STAMP"
mkdir -p "$DEST"
envval() { sed -n "s/^$1=//p" .env | tail -1 | sed "s/^[\"']//; s/[\"']$//"; }
POSTGRES_DB=$(envval POSTGRES_DB); POSTGRES_USER=$(envval POSTGRES_USER)
S3_BUCKET_REPORTS=$(envval S3_BUCKET_REPORTS); S3_BUCKET_DOCUMENTS=$(envval S3_BUCKET_DOCUMENTS)

echo "Dumping PostgreSQL database $POSTGRES_DB ..."
$COMPOSE exec -T postgres pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc > "$DEST/postgres.dump"

echo "Mirroring object storage buckets ..."
for bucket in "${S3_BUCKET_REPORTS:-pmij-reports}" "${S3_BUCKET_DOCUMENTS:-pmij-documents}"; do
  $COMPOSE exec -T -e HOME=/tmp minio sh -c "
    mc alias set local http://127.0.0.1:9000 \"\$MINIO_ROOT_USER\" \"\$MINIO_ROOT_PASSWORD\" >/dev/null &&
    rm -rf /tmp/bk && mkdir -p /tmp/bk/$bucket && mc mirror --quiet local/$bucket /tmp/bk/$bucket >/dev/null &&
    tar -C /tmp/bk -cf - $bucket" > "$DEST/$bucket.tar"
done

(cd "$DEST" && { sha256sum postgres.dump ./*.tar > SHA256SUMS 2>/dev/null || shasum -a 256 postgres.dump ./*.tar > SHA256SUMS; })
echo "Backup written to $DEST"
