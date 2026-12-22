# Configuration reference

All configuration is environment-based (`.env` → Compose → containers). Development defaults:
`.env.example`; production template: `.env.production.example`.

## General

| Variable | Default | Notes |
|---|---|---|
| `ENVIRONMENT` | development | `production` enables strict validation |
| `ALLOW_MOCK_SERVICES` | false (true in dev) | required for mock LLM, hash embeddings, demo login, sample ingestion |
| `ENABLE_DEV_AUTH` | false | `/api/v1/auth/dev-token` demo personas |
| `LOG_LEVEL`, `LOG_JSON` | INFO, true | structured logs with request ids, secrets redacted |
| `CORS_ALLOWED_ORIGINS` | http://localhost:8080 | comma separated; `*` rejected in production |
| `NGINX_HTTP_PORT` / `NGINX_HTTPS_PORT` | 8080 / 443 | |
| `DEBUG_PORT_API`, `DEBUG_PORT_MCP`, `DEBUG_PORT_MOCK_CMS`, `DEBUG_PORT_POSTGRES`, `DEBUG_PORT_MINIO_CONSOLE` | 18000, 18001, 18090, 15432, 19001 | dev only, bound to 127.0.0.1 |

## Secrets (≥ 32 chars, no `dev-`/`change-me` markers in production — `make secrets`)

`JWT_SECRET`, `RAILS_ASSERTION_SECRET` (shared with Rails), `MCP_SERVICE_TOKEN`,
`MCP_USER_ASSERTION_SECRET`, `INTERNAL_API_TOKEN`, `POSTGRES_PASSWORD`, `REDIS_PASSWORD`,
`MINIO_ROOT_PASSWORD`, `S3_SECRET_KEY`, `BOOTSTRAP_ADMIN_PASSWORD`, `CMS_API_KEY`, LLM keys.

## Data stores

`POSTGRES_DB/USER/PASSWORD`, `REDIS_PASSWORD`, `S3_ENDPOINT_URL`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`,
`S3_BUCKET_REPORTS`, `S3_BUCKET_DOCUMENTS`, `MINIO_ROOT_USER/PASSWORD`, `MINIO_IMAGE`.

## CMS / MCP

| Variable | Notes |
|---|---|
| `CMS_BASE_URL` | CMS root URL (`${CMS_BASE_URL}` in the mapping; default the mock CMS) |
| `CMS_ALLOWED_HOSTS` | **authoritative** host allowlist (comma separated); the mapping's `allowed_hosts: []` adds nothing |
| `CMS_API_KEY` | credential referenced by the mapping (`secret_env`), never interpolated into it |
| `CMS_AUTH_TYPE` | `query` (default: `?api_key=`, as the PMIJ CMS requires) \| `api_key` (header) \| `bearer` \| `basic` \| `none` |
| `CMS_AUTH_PARAM` | query parameter name for `query` auth (default `api_key`) |
| `SESSIONS_CACHE_SECONDS` / `SESSIONS_CACHE_MAX_STALE_SECONDS` / `SESSIONS_CACHE_FALLBACK_SECONDS` | ScentXP session cache in the MCP server: fresh window (600 s), stale-while-revalidate window (3600 s), and the fallback when the CMS is down (86400 s) |
| `SCENTXP_TIMEZONE` | days and hours in session reports (default `Asia/Tokyo`) |
| `SCENTXP_LOCATION` | location (site) of all ScentXP sessions until the CMS sends one (default `PMI-GINZA`); site-scoped users need this site |
| `CMS_NAME` / `CMS_IS_MOCK` | connection name (default `pmij-cms`); mock flag `true`/`false`/`auto` (default: mock only for `http://mock-cms`) |
| `MCP_TOOL_TIMEOUT_SECONDS` | default 20 |
| `CMS_MAPPING_FILE` | default `/app/config/cms_mapping.yaml` |
| `MOCK_CMS_DEVICE_COUNT` | dev mock size (≥ 50) |

## LLM

`LLM_PROVIDER` (mock, openai, anthropic, gemini, ollama, openai_compatible), `LLM_MODEL`,
`LLM_API_KEY`, `LLM_BASE_URL`, `LLM_TEMPERATURE`, `LLM_MAX_TOKENS`, `LLM_TIMEOUT_SECONDS`,
`LLM_NUM_RETRIES`, `LLM_FALLBACK_ENABLED` (+ `LLM_FALLBACK_PROVIDER`, `LLM_FALLBACK_MODEL`),
`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`.

## Agent limits

`AGENT_MAX_ITERATIONS` (6), `AGENT_MAX_TOOL_CALLS` (10), `AGENT_TOKEN_BUDGET` (24000),
`AGENT_REQUEST_TIMEOUT_SECONDS` (120), `AGENT_TOOL_TIMEOUT_SECONDS` (20),
`CONVERSATION_HISTORY_MESSAGES` (12), `RATE_LIMIT_PER_MINUTE` (60), `RATE_LIMIT_CHAT_PER_MINUTE` (20).

## Embeddings / RAG

`INSTALL_ML` (build arg: sentence-transformers + CPU torch), `EMBEDDING_PROVIDER`
(sentence_transformers | hash), `EMBEDDING_MODEL` (BAAI/bge-m3), `EMBEDDING_DIMENSION` (1024),
`EMBEDDING_DEVICE` (cpu), `RERANKER_ENABLED`, `RERANKER_MODEL`, `RAG_TOP_K` (6),
`RAG_CANDIDATE_K` (30), `RAG_RRF_K` (60), `RAG_MIN_SIMILARITY` (provider default),
`ERROR_CODE_PATTERN`, `ERROR_CODE_EXCLUDED_PREFIXES`, `MAX_UPLOAD_BYTES` (5 MB), `MAX_UPLOAD_FILES` (20).

## Reports & retention

`REPORT_RETENTION_DAYS` (90), `CONVERSATION_RETENTION_DAYS` (365), `AUDIT_RETENTION_DAYS` (730),
`REPORT_DEFAULT_SLA_TARGET` (99.0), `REPORT_MAX_PERIOD_DAYS` (366), `WORKER_CONCURRENCY` (2),
`API_WORKERS` (prod, 2). Retention values can also be changed at runtime in **Admin → Settings**.

## LINE/Telegram support tickets (tmsupport, DF-10)

`TMSUPPORT_ENABLED` (false). Telegram: `TMSUPPORT_TELEGRAM_BOT_TOKEN`, `TMSUPPORT_TELEGRAM_ADMIN_IDS` (comma
separated numeric ids). LINE: `TMSUPPORT_LINE_CHANNEL_ACCESS_TOKEN`, `TMSUPPORT_LINE_CHANNEL_SECRET`,
`TMSUPPORT_LINE_ADMIN_IDS` (U… ids); webhook URL `<TMSUPPORT_PUBLIC_BASE_URL>/webhooks/line`.
`TMSUPPORT_PUBLIC_BASE_URL` (empty = `PUBLIC_BASE_URL`; must be public https for LINE webhooks and media).
Translation/transcription: `OPENAI_API_KEY`, `TMSUPPORT_TRANSLATION_MODEL`
(gpt-4o-mini), `TMSUPPORT_TRANSCRIPTION_MODEL` (gpt-4o-mini-transcribe), `TMSUPPORT_TRANSCRIPTION_FALLBACK_MODEL`
(gpt-4o-transcribe). `TMSUPPORT_MIN_CONFIDENCE` (0.55) for automatic guidance, `TMSUPPORT_MAX_MEDIA_BYTES` (20 MB),
`TMSUPPORT_WEBHOOK_RATE_LIMIT_PER_MINUTE` (600). Only one process may poll a Telegram bot token: the api process
holding the Redis lock `tmsupport:leader` polls; stop any other bot using the same token. Bot admins from `.env`
are always admins; other bot accounts are managed in **Support desk → Accounts & requests**. Import the old
standalone bot's data once with `python -m app.tmsupport.import_sqlite <tickets.db> --media-dir <media>`.
Pod action buttons in the bots need `KNX_MCP_ENABLED` (the `knx` profile) and a bot account bound with `/link` to a
dashboard user whose role has `pod:control` (admin, support); a button expires after 60 minutes.

## Runtime settings (Admin → Settings)

`assistant.suggested_questions`, `assistant.welcome_message`, `assistant.branding`,
`retention.reports_days`, `retention.conversations_days`, `retention.audit_days`, `rag.top_k`.
