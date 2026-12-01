# Architecture

## Components

| Service | Image | Role |
|---|---|---|
| `nginx` | nginx-unprivileged 1.27 | Only public entry point. Routes `/api` and `/health` to the API (SSE unbuffered), everything else to `admin-frontend`. Blocks `/internal` and `/metrics`. Re-resolves upstreams via Docker DNS. |
| `api` | `backend` | FastAPI: auth, chat (JSON + SSE), conversations, knowledge, reports, admin, health/metrics. Runs the LangGraph orchestrator in-process. |
| `worker` | `backend` | Celery: document indexing, report generation (queues `indexing`, `reports`, `default`). |
| `scheduler` | `backend` | Celery Beat: report schedules (every minute), retention (daily), stuck-job recovery. |
| `migrate` | `backend` | One-shot: `alembic upgrade head` + bootstrap (RBAC, admin, templates, embedding model, dev samples). |
| `mcp-server` | `mcp-server` | MCP server (official SDK 2.x, Streamable HTTP, stateless JSON). Read-only CMS tools with service-token auth, user assertions, site filtering, timeouts and audit logs. |
| `mock-cms` | `mock-cms` | Dev-only deterministic CMS JSON API (defined only in `docker-compose.dev.yml`). |
| `admin-frontend` | `admin-frontend` | Static admin SPA, widget bundle (`/widget/`) and demo page (`/demo/`). |
| `postgres` | pgvector/pgvector:pg17 | Relational data, pgvector embeddings (HNSW), full-text search. |
| `redis` | redis 7.4 | Celery broker/results, rate limiting, chat cancellation signals. |
| `minio` / `minio-init` | bitnamilegacy/minio 2025.4.22 | S3-compatible storage for reports, snapshots and document archives; init creates buckets + least-privilege user. |
| optional | `ollama`, `prometheus`, `grafana` profiles | Local LLM; metrics and dashboards. |

### Networks

* `frontend` — nginx, admin-frontend (published port).
* `backend` (internal) — nginx, api, worker, mcp-server, mock-cms.
* `data` (internal) — postgres, redis, minio, api, worker, scheduler, migrate.
* `egress` — api, worker, migrate, mcp-server (LLM providers, model downloads, the real CMS).

## Request flow (chat)

1. Browser widget → Rails `/ai/chat/stream` (session + CSRF) → Python `/api/v1/chat/stream` with a
   60-second HS256 user assertion (user, roles, permitted sites).
2. `authenticate_token` verifies it and synchronises the user, roles and site access (Rails is the source of truth).
3. `ChatService.prepare` validates page context identifiers **through MCP as that user**
   (`get_device` / `get_site` / `get_incident`); inaccessible context → 403.
4. The LangGraph orchestrator classifies the intent and runs one of three modes (see
   [ai-orchestration.md](ai-orchestration.md)), emitting SSE events as it goes.
5. Tool calls go through `ToolExecutor` (allowlist → permission → JSON-schema validation → timeout →
   audit row). CMS tools call the MCP server with the service token + a signed MCP user assertion;
   the MCP server enforces permissions and site filtering again.
6. The final message, sources, attachments, tool activity, usage and an agent-execution trace are persisted.

## Request flow (reports)

`POST /reports` or the chat workflow → validated `ReportSpec` → authorization (permission + sites) →
`reports` + `report_runs` rows → Celery `generate_report_task` → data collection **via MCP as the
report owner** → snapshot (JSON in object storage + `report_snapshots` row with SHA-256) → Pandas
analytics → documented resolutions from the knowledge base → narrative (LLM, falls back to template)
→ PDF/XLSX/HTML → object storage → `report_files` → authorized download (ownership enforced; files
streamed through the API/Rails, never public URLs).

## Design decisions

| Decision | Rationale |
|---|---|
| **Single path to the CMS via MCP** — chat agents *and* the report collector use the MCP client. | Authorization, host allowlisting, field mapping and auditing live in one place. |
| **Live CMS data is never embedded.** | Only support documents are in the vector store; operational data is fetched live per request. |
| **Dimensionless `vector` column + `dimension` + per-dimension partial HNSW indexes** (384/768/1024). | Several embedding models can coexist; vectors of different models/dimensions can never be compared (queries filter on `embedding_model_id` and `dimension` and cast to `vector(N)`). Switching models = register + `reindex-all`. |
| **Relevance gate before citing** (error-code match, keyword coverage or model-specific similarity). | Hybrid search always returns nearest neighbours; without the gate an unrelated issue could be presented as a "documented resolution". Found and fixed by an integration test. |
| **Rule-based intent fast path + LLM classification only when unsure.** | Cheap, deterministic routing for obvious requests; LLM for ambiguous ones. One LLM client is shared by all capabilities (no multi-agent overhead). |
| **Deterministic mock LLM driven by `hints`.** | Full functionality and reproducible tests without credentials; real providers ignore hints and use the prompts. |
| **Cross-provider fallback disabled by default.** | Confidential prompts must not silently move to another vendor. |
| **Metrics in Pandas; narrative from metrics only.** | Authoritative, reproducible numbers; formulas documented in every report. |
| **Static SVG charts in PDFs, Plotly in HTML.** | Plotly static export needs a headless Chrome (Kaleido); SVG keeps the PDF pipeline dependency-free. |
| **Rails assertions instead of sharing sessions.** | Rails keeps authN/authZ; the Python service never sees CMS cookies or passwords. |
| **CMS config in YAML with dashboard override (env allowlist authoritative).** | Real API spec not yet available: mapping is configuration. Admins can edit endpoints/fields, but only hosts in `CMS_ALLOWED_HOSTS` and only `CMS_*` secret env vars are usable (prevents SSRF/secret exfiltration from the dashboard). |
| **MinIO via `bitnamilegacy/minio`.** | MinIO stopped publishing community images on Docker Hub/Quay in 2025; any S3-compatible store works in production. |
| **NGINX upstream `resolve`.** | Restarted containers get new IPs; NGINX would otherwise keep stale addresses (observed during testing). |
| **Initial migration rendered from the models by Alembic's autogenerate renderer**, plus hand-written extension/HNSW/trigram DDL. | Same output as autogenerate against an empty DB; HNSW expression indexes are not autogeneratable. |
