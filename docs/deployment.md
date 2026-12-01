# Deployment, backup & troubleshooting

## Development

```bash
cp .env.example .env
docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build -d      # or: make up
```

Startup order is enforced by health checks: postgres/redis/minio → minio-init + migrate (Alembic +
bootstrap + sample ingestion) → api/worker/scheduler/mcp-server → admin-frontend → nginx.

Optional profiles: `--profile ollama`, `--profile prometheus`, `--profile grafana`
(Grafana on 127.0.0.1:3000 with a provisioned PMIJ dashboard; Prometheus on 127.0.0.1:19090).

## Production

1. Host: Docker Engine + Compose v2.24+, 4+ vCPU, 12+ GB RAM (bge-m3 runs in api and worker), 40+ GB disk.
2. `cp .env.production.example .env`; fill every `REPLACE_ME` (`make secrets` prints strong values);
   set `CMS_BASE_URL`, `CMS_ALLOWED_HOSTS`, `CMS_API_KEY`, the LLM provider and `CORS_ALLOWED_ORIGINS`.
3. Update `mcp-server/config/cms_mapping.yaml` for the real CMS API (see [mcp.md](mcp.md)) and set
   `connection.is_mock: false`.
4. TLS: put `fullchain.pem`/`privkey.pem` into `TLS_CERT_DIR`, copy
   `infrastructure/nginx/prod.d/tls.conf.example` → `tls.conf`, and change `conf.d/default.conf` to
   redirect HTTP to HTTPS.
5. Validate and start:
   ```bash
   docker compose -f docker-compose.yml -f docker-compose.prod.yml config --quiet
   docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
   make prod-check     # fails if any insecure default/mock is configured
   ```
6. Configure Rails (see [integrations/ruby-on-rails/README.md](../integrations/ruby-on-rails/README.md)).
   Rails must reach the API on the internal network (e.g. publish `api:8000` only on a private
   interface, or route `/api` through NGINX restricted to Rails source IPs).

Only NGINX publishes ports in production. Services restart automatically (`restart: always`),
shut down gracefully (API 25 s, worker 120 s for running reports) and log JSON with rotation.

**Scaling**: `api` is stateless (cancellation via Redis) — scale with `--scale api=N`; NGINX
re-resolves upstreams. Scale `worker` for indexing/report throughput. Run exactly one `scheduler`.

**Managed services**: point `DATABASE_URL`-related variables at managed PostgreSQL 16+/17 with
pgvector ≥ 0.7 (`CREATE EXTENSION vector, pg_trgm`), Redis 7, and any S3 store; remove the
corresponding services from the Compose files.

## Backup & restore

```bash
make backup                                  # PostgreSQL dump + MinIO buckets → backups/<UTC timestamp>/ (+ SHA256SUMS)
make restore BACKUP=backups/20261201T094222Z # verifies checksums, asks for confirmation, stops app services
```

Back up off-host daily; include `.env` in your secret store (not with the backup). The vector
index is inside PostgreSQL; embeddings can always be rebuilt with **Reindex all**. The `model-cache`
volume needs no backup (re-downloaded). Test restores regularly.

## Upgrades

`git pull && docker compose ... up -d --build` — `migrate` applies new Alembic revisions before the
API starts. Lockfiles (`uv.lock`, `package-lock.json`) pin every dependency; regenerate with
`make lock` and run `make test test-e2e` before deploying.

## Troubleshooting

| Symptom | Check / fix |
|---|---|
| `migrate` exits 1 | `docker compose logs migrate` — DB credentials, pgvector extension, or a settings validation error (production refuses insecure values). |
| API unhealthy / readiness `degraded` | `curl localhost:8080/health/ready` shows which dependency fails (database, redis, object_storage, mcp_server). |
| Chat says "MCP server unavailable" | `docker compose logs mcp-server`; check `MCP_SERVICE_TOKEN` matches in api and mcp-server; `host_not_allowed` → add the CMS host to `CMS_ALLOWED_HOSTS` **and** the mapping's `allowed_hosts`. |
| `cms_auth_error` | CMS rejected the credential: check `CMS_API_KEY` / auth type and header in the mapping. |
| Answers not streaming (arrive at once) | Proxies in front of NGINX/Rails must disable buffering for `/chat/stream` (`proxy_buffering off`, `X-Accel-Buffering: no`); `Rack::Deflater` must skip `text/event-stream`. |
| First request slow / worker memory high | bge-m3 loads on first use (~2.3 GB RAM). Pre-warm by indexing a document; or choose a smaller model (`BAAI/bge-small-en-v1.5`, 384-d) and reindex. |
| "Embedding dimension mismatch" | `EMBEDDING_DIMENSION` must match the model; after changing models run **Reindex all**. |
| Documents stuck in `pending` | worker down or broker unreachable; the scheduler re-queues stuck documents every 10 minutes. |
| Reports fail | Admin → Reports → report → Runs shows the error; check worker logs and MinIO (`minio-init` must have created the buckets/user). |
| 401 from Rails gateway | Shared secret mismatch (`PMIJ_AI_ASSERTION_SECRET` ≠ `RAILS_ASSERTION_SECRET`), clock skew > 10 s, or issuer/audience mismatch. |
| 403 "page context is not accessible" | The user lacks access to the device/site in the widget context (expected); verify site mapping in `PmijAiTokenService#site_ids`. |
| Edited NGINX config not applied | `docker compose exec nginx nginx -s reload -c /etc/nginx/pmij/nginx.conf` (the directory is mounted read-only). |
| Port already in use on the host | change `NGINX_HTTP_PORT` or the `DEBUG_PORT_*` variables in `.env`. |
