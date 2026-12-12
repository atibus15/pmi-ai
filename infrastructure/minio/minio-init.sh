#!/bin/sh

# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (infrastructure/minio/minio-init.sh)
#   Purpose   : Creates report/document buckets and a least-privilege application user in MinIO.
#   Data flow : DF-0
#   Input     : MinIO root credentials
#   Output    : buckets, user, policy
#   Used by   : `minio-init` service
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
# Creates the report/document buckets and a least-privilege application user.
set -eu

mc alias set local http://minio:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null

for bucket in "$S3_BUCKET_REPORTS" "$S3_BUCKET_DOCUMENTS"; do
  mc mb --ignore-existing "local/$bucket"
  mc anonymous set none "local/$bucket" >/dev/null
done

cat > /tmp/pmij-app-policy.json <<EOF
{
  "Version": "2012-10-17",
  "Statement": [
    {"Effect": "Allow", "Action": ["s3:GetBucketLocation", "s3:ListBucket"],
     "Resource": ["arn:aws:s3:::${S3_BUCKET_REPORTS}", "arn:aws:s3:::${S3_BUCKET_DOCUMENTS}"]},
    {"Effect": "Allow", "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
     "Resource": ["arn:aws:s3:::${S3_BUCKET_REPORTS}/*", "arn:aws:s3:::${S3_BUCKET_DOCUMENTS}/*"]}
  ]
}
EOF

mc admin policy create local pmij-app /tmp/pmij-app-policy.json >/dev/null 2>&1 || true
if ! mc admin user info local "$S3_ACCESS_KEY" >/dev/null 2>&1; then
  mc admin user add local "$S3_ACCESS_KEY" "$S3_SECRET_KEY"
fi
mc admin policy attach local pmij-app --user "$S3_ACCESS_KEY" >/dev/null 2>&1 || true

# Report files are also expired by the application retention job; this is a safety net.
mc ilm rule add --expire-days 400 "local/$S3_BUCKET_REPORTS" >/dev/null 2>&1 || true
echo "minio-init: buckets and application user ready"
