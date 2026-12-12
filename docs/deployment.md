# Deployment, backup & troubleshooting

This guide covers a **single-host Docker Compose deployment**: one Linux server runs every service, and only
NGINX is reachable from outside. Work through the production steps in order. Each step ends with a
check, so a problem shows up at the step that caused it.

* [Development](#development)
* [Production deployment, step by step](#production-deployment-step-by-step)
  1. [Prerequisites](#1-prerequisites)
  2. [Prepare the host](#2-prepare-the-host)
  3. [Create the production `.env`](#3-create-the-production-env)
  4. [Connect the real CMS API](#4-connect-the-real-cms-api)
  5. [Choose the LLM provider](#5-choose-the-llm-provider)
  6. [Enable HTTPS](#6-enable-https)
  7. [Validate the configuration](#7-validate-the-configuration)
  8. [Build and start](#8-build-and-start)
  9. [Verify the deployment](#9-verify-the-deployment)
  10. [Connect the Rails CMS](#10-connect-the-rails-cms)
  11. [Go-live checklist](#11-go-live-checklist)
* [Operations](#operations): upgrades, rollback, scaling, managed services, monitoring
* [Backup & restore](#backup--restore)
* [Troubleshooting](#troubleshooting)

---

## Development

```bash
cp .env.example .env
docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build -d      # or: make up
```

Health checks enforce the startup order: postgres/redis/minio → minio-init + migrate (Alembic +
bootstrap + sample ingestion) → api/worker/scheduler/mcp-server → admin-frontend → nginx (see
[DF-0](data-flow.md#df-0-platform-startup)).

Optional profiles: `--profile ollama`, `--profile prometheus`, `--profile grafana`
(Grafana on 127.0.0.1:3000 with a provisioned PMIJ dashboard; Prometheus on 127.0.0.1:19090).

---

## Production deployment, step by step

In the commands below, `PROD` means:

```bash
PROD="docker compose -f docker-compose.yml -f docker-compose.prod.yml"
```

The Makefile defines the same thing; `make prod-check`, `make prod-up` and `make prod-down` use it.

### 1. Prerequisites

Have these ready before you start:

| Item | Requirement / notes |
|---|---|
| Server | Linux x86_64, **4+ vCPU, 12+ GB RAM** (the bge-m3 embedding model loads in both `api` and `worker`, ~2.3 GB each), **40+ GB disk** |
| Software | Docker Engine 24+ and **Docker Compose v2.24+** (`docker compose version`), `git`, `make`, `openssl` |
| DNS | A hostname for the AI platform, e.g. `ai.example.com`, pointing at the server |
| TLS certificate | `fullchain.pem` + `privkey.pem` for that hostname (corporate CA, Let's Encrypt, …) |
| CMS API | Base URL, API credential, and the endpoint/field layout of the real CMS JSON API (read-only access is enough) |
| LLM | An API key for OpenAI / Anthropic / Gemini / an OpenAI-compatible endpoint, **or** a GPU/CPU host for Ollama |
| Rails CMS | Ability to deploy code and environment variables to the Rails servers |
| Outbound network | The server must reach the CMS API, the LLM provider and (first start only) `huggingface.co` to download bge-m3 |

### 2. Prepare the host

```bash
# Install Docker Engine + Compose plugin (https://docs.docker.com/engine/install/), then:
sudo usermod -aG docker "$USER"          # log out/in afterwards

# Firewall: only SSH and HTTP(S) are public
sudo ufw allow OpenSSH && sudo ufw allow 80/tcp && sudo ufw allow 443/tcp && sudo ufw enable

# Get the code (a release tag is recommended over a branch)
git clone <your-repo-url> /opt/pmij-ai && cd /opt/pmij-ai
git checkout <release-tag>
```

Docker publishes container ports through its own iptables rules, which bypass `ufw`. The production
Compose file only publishes NGINX (80/443). Prometheus and Grafana bind to `127.0.0.1` only.

### 3. Create the production `.env`

```bash
cp .env.production.example .env
chmod 600 .env
make secrets            # prints strong random values for every secret
```

Paste the printed values over the matching `REPLACE_ME` placeholders, then set the remaining
values:

| Variable | Set it to |
|---|---|
| `PUBLIC_BASE_URL` | `https://ai.example.com` |
| `CORS_ALLOWED_ORIGINS` | The AI hostname, plus the CMS origin only if browsers call the AI host directly (not needed with the Rails gateway). `*` is refused. |
| `BOOTSTRAP_ADMIN_EMAIL` / `BOOTSTRAP_ADMIN_PASSWORD` | The first admin account. It is created only if it doesn't exist yet. |
| `POSTGRES_PASSWORD`, `REDIS_PASSWORD`, `MINIO_ROOT_USER`, `MINIO_ROOT_PASSWORD` | Generated values (pick any user name for `MINIO_ROOT_USER`) |
| `JWT_SECRET`, `MCP_SERVICE_TOKEN`, `MCP_USER_ASSERTION_SECRET`, `INTERNAL_API_TOKEN`, `S3_SECRET_KEY` | Generated values (≥ 32 chars, enforced) |
| `RAILS_ASSERTION_SECRET` | Generated value. **The same value goes to Rails as `PMIJ_AI_ASSERTION_SECRET`** (step 10). |
| `CMS_BASE_URL`, `CMS_ALLOWED_HOSTS`, `CMS_API_KEY` | See step 4 |
| `LLM_*` | See step 5 |
| `TLS_CERT_DIR` | Host directory holding the certificate (step 6) |
| `API_WORKERS`, `WORKER_CONCURRENCY` | Start with `2` / `2`; each API worker and Celery process holds its own copy of the embedding model in RAM |
| `GRAFANA_ADMIN_PASSWORD` | Only if you enable the Grafana profile; the default is a dev value |

Keep `ALLOW_MOCK_SERVICES=false`, `ENABLE_DEV_AUTH=false` and `KNOWLEDGE_SAMPLES_ARG=` (empty) as
they are. Store a copy of `.env` in your secret manager, not in git and not in the backup folder.
The full variable reference is in [configuration.md](configuration.md).

### 4. Connect the real CMS API

The MCP server translates its tools into CMS HTTP calls using
[`mcp-server/config/cms_mapping.yaml`](../mcp-server/config/cms_mapping.yaml). The file in the
repository describes the **mock CMS** and must be adapted. Details are in [mcp.md](mcp.md).

1. In `.env`:
   ```dotenv
   CMS_BASE_URL=https://cms.example.com        # overrides connection.base_url in the YAML
   CMS_ALLOWED_HOSTS=cms.example.com            # authoritative host allowlist
   CMS_API_KEY=<credential>                     # referenced from the YAML by env var name
   ```
2. In `cms_mapping.yaml` → `connection`:
   ```yaml
   connection:
     name: production-cms
     base_url: https://cms.example.com
     is_mock: false                       # otherwise answers and reports are labelled "mock data"
     auth:
       type: api_key                      # none | api_key | bearer | basic
       header: X-API-Key                  # the header your CMS expects
       secret_env: CMS_API_KEY            # env var name; must start with CMS_
     allowed_hosts: [cms.example.com]     # MUST include the real host
   ```
   **Update `allowed_hosts`.** The effective allowlist is the *intersection* of `CMS_ALLOWED_HOSTS`
   and the YAML `allowed_hosts`. If the YAML still says `[mock-cms]`, every CMS call is blocked
   with `host_not_allowed`.
3. Map each operation (devices, sites, incidents, availability, logs, metrics …) to the real
   endpoint paths, query parameters, pagination and field names. The tools are read-only: methods
   other than `GET` are rejected by the schema.
4. The YAML is copied into the `mcp-server` image, so **rebuild after editing**
   (`$PROD up -d --build mcp-server`). After go-live, admins can also override the mapping in the
   dashboard (**CMS connection** page). The MCP server picks up the override within 60 s, but
   `CMS_ALLOWED_HOSTS` still applies.

Check: in step 9 you will run each MCP tool from the dashboard against the real CMS.

### 5. Choose the LLM provider

**Cloud provider** (OpenAI shown; `anthropic`, `gemini` and `openai_compatible` work the same way):

```dotenv
LLM_PROVIDER=openai
LLM_MODEL=gpt-4.1-mini
LLM_API_KEY=<key>
LLM_FALLBACK_ENABLED=false     # cross-provider fallback stays off unless you explicitly want it
```

**Self-hosted with Ollama** (no data leaves the network):

```dotenv
LLM_PROVIDER=ollama
LLM_MODEL=llama3.1:8b
LLM_BASE_URL=http://ollama:11434
LLM_API_KEY=
```

Add `--profile ollama` to every `$PROD` command and pull the model once after start:
`$PROD --profile ollama exec ollama ollama pull llama3.1:8b`.

Leave the **embedding model** at `BAAI/bge-m3` / `1024`. If you change it later, set
`EMBEDDING_DIMENSION` to match and run **Reindex all** in the dashboard.

`LLM_PROVIDER=mock` and `EMBEDDING_PROVIDER=hash` are refused in production.

### 6. Enable HTTPS

```bash
sudo mkdir -p /etc/pmij/certs
sudo cp fullchain.pem privkey.pem /etc/pmij/certs/
sudo chmod 644 /etc/pmij/certs/fullchain.pem
sudo chmod 640 /etc/pmij/certs/privkey.pem
sudo chgrp 101 /etc/pmij/certs/privkey.pem   # nginx-unprivileged runs as uid/gid 101
# .env:  TLS_CERT_DIR=/etc/pmij/certs

cp infrastructure/nginx/prod.d/tls.conf.example infrastructure/nginx/prod.d/tls.conf
# edit tls.conf: server_name ai.example.com;
```

Then replace the plain-HTTP server in `infrastructure/nginx/conf.d/default.conf` with a redirect:

```nginx
server {
    listen 8080 default_server;
    location = /nginx-health { return 200 "ok\n"; }   # keeps the container health check working
    location / { return 301 https://$host$request_uri; }
}
```

Behind an existing TLS-terminating load balancer you can skip this step. Keep `default.conf`
as it is, and point the load balancer at port 80. The load balancer must not buffer
`/api/v1/chat/stream` (see Troubleshooting).

### 7. Validate the configuration

```bash
make prod-check
```

This resolves the Compose files and loads the backend settings with the production validator. It
prints `OK: production <provider>` or fails with a message such as
`Insecure production configuration: JWT_SECRET must be at least 32 characters; ALLOW_MOCK_SERVICES must be false`.
Fix every listed item before continuing.

### 8. Build and start

```bash
make prod-up                              # = $PROD up -d --build
$PROD logs -f migrate                     # wait for "embedding_model_active"; the container then exits 0
$PROD ps                                  # every service "running (healthy)", migrate/minio-init "exited (0)"
```

The first start builds the images and downloads bge-m3 into the `model-cache` volume (several
minutes). The `migrate` service applies Alembic migrations, creates roles, the admin user, report
templates and the embedding-model record, and then exits. `api`, `worker` and `scheduler` start only
after it succeeds.

### 9. Verify the deployment

1. **Health**:
   ```bash
   curl -fsS https://ai.example.com/health/live
   curl -fsS https://ai.example.com/health/ready     # database, redis, object_storage, mcp_server all "ok"
   curl -s -o /dev/null -w '%{http_code}\n' https://ai.example.com/metrics      # 404: internal only
   curl -s -o /dev/null -w '%{http_code}\n' https://ai.example.com/internal/v1/cms-config   # 404
   ```
2. **Admin login**: open `https://ai.example.com/` and sign in with `BOOTSTRAP_ADMIN_EMAIL`. Under
   **Users & roles**, create named admin accounts for the people who will run the platform.
3. **CMS connectivity**: **MCP tools** page → run `list_devices`, `get_device_status`,
   `get_offline_devices`, `list_sites`, `list_incidents` and the rest against real IDs. Results must show real data with no "mock" label.
4. **Knowledge base**: upload the real support `.txt` files. Wait for status `indexed`, then on the
   **search** tab test a known error code and check that the right issue is marked *relevant*.
5. **Reports**: generate a small PDF/Excel report for one site and download it.
6. **Smoke test** (optional, through NGINX): `BASE_URL=https://ai.example.com BOOTSTRAP_ADMIN_EMAIL=... BOOTSTRAP_ADMIN_PASSWORD=... ./scripts/smoke-test.sh`
   (logs in, runs a search and a streamed chat).

### 10. Connect the Rails CMS

Follow [integrations/ruby-on-rails/README.md](../integrations/ruby-on-rails/README.md) to install
the gateway controllers, services, routes and the widget partial. Then set these variables on the
Rails servers:

| Rails variable | Value |
|---|---|
| `PMIJ_AI_URL` | How Rails reaches the AI API (choose one option below) |
| `PMIJ_AI_ASSERTION_SECRET` | Exactly the AI `.env` value of `RAILS_ASSERTION_SECRET` |
| `PMIJ_AI_ASSERTION_ISSUER` | `pmij-rails-cms` (= `RAILS_ASSERTION_ISSUER`) |
| `PMIJ_AI_AUDIENCE` | `pmij-ai` |

Choose how Rails reaches the API:

* **Option A, through NGINX (simplest):** `PMIJ_AI_URL=https://ai.example.com`. NGINX already
  proxies `/api/` with buffering disabled for the chat stream. Every request still needs a valid
  signed assertion. To restrict who can call `/api/` without one, add `allow <rails-ip>; deny all;`
  rules in `pmij.locations`. Keep the admin dashboard's own IPs allowed too, because the dashboard
  uses the same `/api/`.
* **Option B, private port:** publish the API only on a private interface with a small override file
  that you add to the `$PROD` command:
  ```yaml
  # docker-compose.rails.yml
  services:
    api:
      ports: ["10.0.0.5:8000:8000"]      # private NIC address of this host
  ```
  Then set `PMIJ_AI_URL=http://10.0.0.5:8000` and allow only the Rails servers in the firewall.

Clocks on both systems must be NTP-synchronised. Assertions live 60 s, and more than 10 s of
skew causes 401s.

Check: on a CMS device page, open the widget and ask *"What is the status of this device?"*.
Then sign in as a user restricted to one site and confirm that other sites' devices are not visible.

### 11. Go-live checklist

- [ ] `make prod-check` passes; `.env` is `chmod 600` and backed up in a secret manager
- [ ] `/health/ready` reports all dependencies `ok`; `/metrics` and `/internal/*` return 404 publicly
- [ ] HTTPS works with HSTS, and HTTP redirects to HTTPS
- [ ] `cms_mapping.yaml` has `is_mock: false`, the real `allowed_hosts`, and every operation tested
- [ ] Real knowledge documents are indexed; no sample documents are loaded
- [ ] Rails gateway works; restricted users see only their sites; CSRF and session auth are enforced
- [ ] Nightly `make backup` is scheduled (cron) and copied off-host; one restore has been tested
- [ ] Log shipping or monitoring is in place (JSON logs on stdout; optional Prometheus/Grafana profiles)
- [ ] `REPORT_RETENTION_DAYS` and the conversation/audit retention settings match your data policy

---

## Operations

### Upgrades

```bash
make backup                                     # always back up before upgrading
git fetch --tags && git checkout <new-release-tag>
make prod-check
make prod-up                                    # rebuilds; migrate applies new Alembic revisions first
$PROD ps && curl -fsS https://ai.example.com/health/ready
```

Lockfiles (`uv.lock`, `package-lock.json`) pin every dependency. If you change dependencies,
regenerate them with `make lock` and run `make test test-e2e` on a dev stack before deploying.

### Rollback

Tag images per release so an earlier version can be started again without rebuilding:

```bash
IMAGE_TAG=1.4.0 make prod-up         # images are named ${IMAGE_PREFIX}/<service>:${IMAGE_TAG}
```

If the new release ran a database migration, the old code may not work with the new schema. In
that case restore the backup taken before the upgrade (`make restore BACKUP=...`) and then start
the old release.

### Scaling

* `api` is stateless (chat cancellation goes through Redis): `$PROD up -d --scale api=3`. NGINX
  re-resolves the upstream on its own.
* Scale `worker` for indexing and report throughput. Each replica needs ~3 GB RAM for bge-m3.
* Run **exactly one** `scheduler`, otherwise schedules fire more than once.

### Managed services

To use managed PostgreSQL 16+/17 with pgvector ≥ 0.7 (`CREATE EXTENSION vector; CREATE EXTENSION pg_trgm;`),
Redis 7, or any S3-compatible store, point the related variables at them (`POSTGRES_*`/database
URL, `REDIS_*`, `S3_ENDPOINT_URL` + keys and buckets). Then remove the matching services from the
Compose files. Create the two buckets (`S3_BUCKET_REPORTS`, `S3_BUCKET_DOCUMENTS`) yourself, because
`minio-init` only handles the bundled MinIO.

### Monitoring and logs

* Logs: every service writes JSON to stdout, rotated by Docker (5 × 20 MB per container).
  View them with `$PROD logs -f api worker mcp-server`.
* Metrics: `$PROD --profile prometheus --profile grafana up -d` starts Prometheus (127.0.0.1:19090)
  and Grafana (127.0.0.1:3000) with the PMIJ dashboard. Reach them through an SSH tunnel.
* The admin dashboard has **Usage & latency**, **MCP tools** and **Audit logs** pages (see
  [DF-9](data-flow.md#df-9-observability--audit)).

Services restart automatically (`restart: always`), shut down gracefully (API 25 s, worker 120 s
for running reports) and log JSON with rotation.

---

## Backup & restore

```bash
make backup                                  # PostgreSQL dump + MinIO buckets → backups/<UTC timestamp>/ (+ SHA256SUMS)
make restore BACKUP=backups/20261201T094222Z # verifies checksums, asks for confirmation, stops app services
```

Example nightly cron entry (as the deploy user):

```cron
30 2 * * *  cd /opt/pmij-ai && make backup >> /var/log/pmij-backup.log 2>&1
```

Copy `backups/` off-host every day, and keep `.env` in your secret store rather than with the
backup. The vector index lives inside PostgreSQL. Embeddings can always be rebuilt with
**Reindex all**. The `model-cache` volume needs no backup because the model is downloaded again.
Test a restore regularly.

---

## Troubleshooting

| Symptom | Check / fix |
|---|---|
| `migrate` exits 1 | `docker compose logs migrate`: DB credentials, pgvector extension, or a settings validation error (production refuses insecure values). |
| API unhealthy / readiness `degraded` | `curl localhost:8080/health/ready` shows which dependency fails (database, redis, object_storage, mcp_server). |
| Chat says "MCP server unavailable" | `docker compose logs mcp-server`; check that `MCP_SERVICE_TOKEN` matches in api and mcp-server. |
| `host_not_allowed` | The CMS host must be in `CMS_ALLOWED_HOSTS` **and** in the mapping's `allowed_hosts` (the two are intersected). Rebuild `mcp-server` after editing the YAML. |
| Answers or reports labelled "mock data" | `connection.is_mock` is still `true` in `cms_mapping.yaml` (or in the admin override). |
| `cms_auth_error` | The CMS rejected the credential: check `CMS_API_KEY`, the auth type and the header in the mapping. |
| Answers not streaming (arrive at once) | Proxies in front of NGINX/Rails must disable buffering for `/chat/stream` (`proxy_buffering off`, `X-Accel-Buffering: no`); `Rack::Deflater` must skip `text/event-stream`. |
| First request slow / worker memory high | bge-m3 loads on first use (~2.3 GB RAM). Pre-warm it by indexing a document, or choose a smaller model (`BAAI/bge-small-en-v1.5`, 384-d) and reindex. |
| "Embedding dimension mismatch" | `EMBEDDING_DIMENSION` must match the model. After changing models, run **Reindex all**. |
| Documents stuck in `pending` | The worker is down or the broker is unreachable. The scheduler re-queues stuck documents every 10 minutes. |
| Reports fail | Admin → Reports → report → Runs shows the error. Check the worker logs and MinIO (`minio-init` must have created the buckets and user). |
| 401 from Rails gateway | Shared secret mismatch (`PMIJ_AI_ASSERTION_SECRET` ≠ `RAILS_ASSERTION_SECRET`), clock skew > 10 s, or issuer/audience mismatch. |
| 403 "page context is not accessible" | The user lacks access to the device/site in the widget context (expected). Verify the site mapping in `PmijAiTokenService#site_ids`. |
| NGINX fails to start after enabling TLS | Certificate path or permissions: the files must be readable by uid/gid 101 inside `TLS_CERT_DIR`. Check with `$PROD logs nginx`. |
| Edited NGINX config not applied | `docker compose exec nginx nginx -s reload -c /etc/nginx/pmij/nginx.conf` (the directory is mounted read-only). |
| Port already in use on the host | Change `NGINX_HTTP_PORT` or the `DEBUG_PORT_*` variables in `.env`. |
