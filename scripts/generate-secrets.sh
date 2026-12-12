#!/bin/sh

# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (scripts/generate-secrets.sh)
#   Purpose   : Prints strong random secrets for a production .env.
#   Data flow : DF-0
#   Input     : -
#   Output    : KEY=value lines
#   Used by   : make secrets
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
# Prints strong random values for every secret in .env.production.example.
set -eu
gen() { openssl rand -hex 32 2>/dev/null || head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n'; }
for name in POSTGRES_PASSWORD REDIS_PASSWORD JWT_SECRET RAILS_ASSERTION_SECRET MCP_SERVICE_TOKEN \
            MCP_USER_ASSERTION_SECRET INTERNAL_API_TOKEN MINIO_ROOT_PASSWORD S3_SECRET_KEY; do
  echo "$name=$(gen)"
done
echo "BOOTSTRAP_ADMIN_PASSWORD=$(gen | cut -c1-20)Aa1!"
echo "# Share RAILS_ASSERTION_SECRET with the Rails CMS as PMIJ_AI_ASSERTION_SECRET."
