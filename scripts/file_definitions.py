# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (scripts/file_definitions.py)
#   Purpose   : Maintains the FILE DEFINITION header in every source file (this script).
#   Data flow : documentation
#   Input     : mapping in this file
#   Output    : updated file headers
#   Used by   : developers (python scripts/file_definitions.py)
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Inserts/refreshes a standard "FILE DEFINITION" header in every source file.

Each header states the file's purpose, the data flow(s) it belongs to (DF-0 .. DF-9, see
docs/data-flow.md), its inputs, outputs and its callers. Idempotent: re-running replaces the
existing header. Usage (from the repository root):  python scripts/file_definitions.py
"""

from __future__ import annotations

import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MARK = "FILE DEFINITION"

# path: (purpose, flows, inputs, outputs, used_by)
D: dict[str, tuple[str, str, str, str, str]] = {
    # ------------------------------------------------------------------ backend: entry points
    "backend/app/__init__.py": ("Root package of the PMIJ AI backend (API, agents, RAG, reporting, workers).",
        "DF-0", "-", "-", "uvicorn (app.main), celery (app.workers.celery_app), alembic"),
    "backend/app/main.py": ("FastAPI application factory: middleware (request id, metrics, security headers), error handlers, router registration, embedding-model warm-up.",
        "DF-0 entry point for DF-1/2/4/5/6/8/9", "HTTP requests from NGINX (or Rails internally)", "JSON / SSE responses",
        "uvicorn in the `api` container"),
    "backend/app/bootstrap.py": ("One-shot initialisation run by the `migrate` service after Alembic: seeds permissions/roles/admin, report templates, activates the embedding model, backfills embeddings and (dev only) ingests knowledge/samples.",
        "DF-0, DF-4", ".env settings, knowledge/samples/*.txt", "rows in users/roles/permissions/report_templates/embedding_models, indexed sample documents",
        "`migrate` service command; tests (conftest)"),
    # ------------------------------------------------------------------ core
    "backend/app/core/__init__.py": ("Infrastructure building blocks shared by every layer (config, DB, Redis, storage, logging, metrics, errors).",
        "DF-0", "-", "-", "all backend modules"),
    "backend/app/core/config.py": ("Typed environment configuration (pydantic-settings) and the production safety validator that refuses insecure secrets or mock services.",
        "DF-0 (affects every flow)", "environment variables / .env", "Settings object via get_settings()", "every backend module"),
    "backend/app/core/db.py": ("Async SQLAlchemy engine/session management: request-scoped sessions for the API and fresh NullPool sessions for Celery tasks.",
        "DF-0 (persistence for every flow)", "DATABASE_URL", "AsyncSession", "API dependencies (get_db), services, workers, bootstrap"),
    "backend/app/core/errors.py": ("Application exception hierarchy mapped to HTTP status codes (400/401/403/404/409/429/502).",
        "all flows", "-", "AppError subclasses -> JSON error responses", "services, API, security"),
    "backend/app/core/logging.py": ("Structured JSON logging with request-id/user-id correlation and automatic secret redaction.",
        "DF-9", "log events from all modules", "stdout JSON lines", "main.py, celery_app.py, all modules"),
    "backend/app/core/metrics.py": ("Prometheus metric definitions (HTTP, LLM tokens/latency, tool calls, RAG queries, reports).",
        "DF-9", "increments from API middleware, gateway, tool executor, retrieval, reports", "/metrics exposition", "main.py, ai/gateway.py, agents/tools.py, rag/retrieval.py, reporting/service.py"),
    "backend/app/core/redis.py": ("Shared async Redis client (rate limits, chat cancellation flags and owners).",
        "DF-2, DF-9", "REDIS_URL", "Redis connection", "security/ratelimit.py, services/chat.py, health"),
    "backend/app/core/storage.py": ("S3-compatible object storage wrapper (MinIO in dev) for reports, snapshots and archived documents.",
        "DF-4, DF-6", "bytes + bucket/key", "stored objects / bytes", "reporting/service.py, api/v1/knowledge.py, api/v1/reports.py, workers"),
    # ------------------------------------------------------------------ models
    "backend/app/models/__init__.py": ("Exports all SQLAlchemy ORM models (used by Alembic metadata and services).",
        "all flows (persistence)", "-", "ORM classes", "services, API, migrations/env.py"),
    "backend/app/models/base.py": ("Declarative base with naming conventions plus UUID primary-key and timestamp mixins.",
        "DF-0", "-", "Base, UUIDPk, Timestamps", "all model modules"),
    "backend/app/models/auth.py": ("Users, roles, permissions (RBAC) and per-user site access tables.",
        "DF-1", "Rails assertions / admin edits", "users, roles, permissions, role_permissions, user_roles, user_site_access", "services/auth.py, api/v1/admin.py, bootstrap.py"),
    "backend/app/models/conversation.py": ("Conversations, messages, message sources (citations), attachments (reports) and feedback.",
        "DF-2", "chat runs, feedback", "conversations, messages, message_sources, message_attachments, feedback", "services/chat.py, api/v1/conversations.py"),
    "backend/app/models/knowledge.py": ("Knowledge base tables: documents, versions, issues, chunks (with generated tsvector), per-model embeddings (dimensionless pgvector) and retrieval logs.",
        "DF-4, DF-5", "parsed/chunked TXT documents, embeddings", "rows queried by hybrid retrieval", "rag/ingestion.py, rag/retrieval.py, agents/tools.py"),
    "backend/app/models/integration.py": ("CMS connection/endpoint mappings, MCP connections, tool executions, AI providers, AI usage logs and agent executions.",
        "DF-3, DF-8, DF-9", "admin config, tool calls, LLM calls", "configuration + audit/usage rows", "api/v1/admin.py, agents/tools.py, services/chat.py, api/internal.py"),
    "backend/app/models/report.py": ("Report templates, reports, runs (attempts), data snapshots, generated files and schedules.",
        "DF-6, DF-7", "report requests, worker results", "report rows + file metadata", "reporting/service.py, api/v1/reports.py, workers/scheduling.py"),
    "backend/app/models/system.py": ("Runtime system settings (admin-editable) and audit log.",
        "DF-8, DF-9", "admin changes, security events", "system_settings, audit_logs", "services/audit.py, api/v1/admin.py, workers/scheduling.py"),
    # ------------------------------------------------------------------ schemas
    "backend/app/schemas/__init__.py": ("Pydantic request/response schemas package.", "DF-2", "-", "-", "API routers"),
    "backend/app/schemas/chat.py": ("Validated chat/conversation API contracts (ChatRequest with page context, MessageOut with sources/attachments, feedback).",
        "DF-2", "JSON request bodies", "validated objects / response models", "api/v1/chat.py, api/v1/conversations.py, services/chat.py"),
    "backend/app/repositories/__init__.py": ("Reserved package from the target layout; data access is currently done in services with SQLAlchemy directly.",
        "-", "-", "-", "(unused)"),
    "backend/app/integrations/__init__.py": ("Reserved package from the target layout; the CMS adapter lives in the separately deployed mcp-server.",
        "-", "-", "-", "(unused)"),
    # ------------------------------------------------------------------ security
    "backend/app/security/__init__.py": ("Security primitives: tokens, RBAC, sanitisation, redaction, rate limiting, spreadsheet safety.",
        "DF-1 and cross-cutting", "-", "-", "API, services, agents, reporting"),
    "backend/app/security/tokens.py": ("JWT handling: local access tokens, verification of Rails user assertions, and signing of MCP user assertions.",
        "DF-1, DF-3", "Bearer tokens, user identity", "verified claims / signed assertions", "services/auth.py, api/v1/auth.py, mcp/client.py"),
    "backend/app/security/permissions.py": ("Permission codes, default roles and the Principal (authenticated user) with permission and site-access checks.",
        "DF-1 (used in DF-2/3/5/6/8)", "user roles/sites", "Principal.require / can_access_site / filter_sites", "every service and router"),
    "backend/app/security/passwords.py": ("Argon2 password hashing/verification and password strength rules for local users.",
        "DF-1", "plain passwords", "hashes / verification result", "services/auth.py, api/v1/admin.py, bootstrap.py"),
    "backend/app/security/ratelimit.py": ("Fixed-window rate limiting in Redis (in-memory fallback).",
        "DF-1, DF-2", "user/IP key", "RateLimitedError (429) when exceeded", "api/deps.py, api/v1/chat.py, api/v1/auth.py"),
    "backend/app/security/redaction.py": ("Redacts secrets (bearer tokens, JWTs, API keys, passwords) from logs, audit details and tool arguments.",
        "DF-9", "log/audit/tool data", "redacted copies", "core/logging.py, services/audit.py, agents/tools.py"),
    "backend/app/security/sanitization.py": ("Prompt-injection defence: normalises, detects and neutralises instruction-like text and wraps untrusted data in <untrusted_data> blocks.",
        "DF-2, DF-4, DF-5", "user text, documents, CMS/tool results", "safe strings for the LLM, injection flags", "agents/orchestrator.py, rag/ingestion.py, services/chat.py, reporting/service.py"),
    "backend/app/security/spreadsheet.py": ("Spreadsheet formula-injection guard for Excel output.",
        "DF-6", "cell values", "safe cell values", "reporting/renderers.py"),
    # ------------------------------------------------------------------ services
    "backend/app/services/__init__.py": ("Application services (business logic between API routers and models).", "-", "-", "-", "API routers"),
    "backend/app/services/auth.py": ("Resolves bearer tokens to Principals: verifies Rails assertions and syncs user/roles/sites, or local access tokens; local login.",
        "DF-1", "Authorization header", "Principal", "api/deps.py, api/v1/auth.py"),
    "backend/app/services/audit.py": ("Writes redacted audit log entries for security-relevant actions.",
        "DF-9", "action, actor, resource, details", "audit_logs rows", "API routers, services/chat.py"),
    "backend/app/services/chat.py": ("Chat service: validates page context through MCP, persists conversation/messages, runs the orchestrator with timeout and cancellation, stores sources, attachments, usage and execution trace.",
        "DF-2 (core), DF-3 (context validation)", "message, conversation id, page context, Principal", "assistant Message + SSE events via emit()", "api/v1/chat.py"),
    "backend/app/services/serializers.py": ("Converts ORM messages/reports into API response shapes (incl. live report status for attachments).",
        "DF-2, DF-6", "Message/Report rows", "MessageOut / dicts", "api/v1/chat.py, api/v1/conversations.py, api/v1/reports.py"),
    "backend/app/services/usage.py": ("Persists collected LLM usage records (tokens, latency, cost) to ai_usage_logs.",
        "DF-9", "UsageRecorder", "ai_usage_logs rows", "services/chat.py, reporting/service.py, api/v1/admin.py"),
    # ------------------------------------------------------------------ api
    "backend/app/api/__init__.py": ("HTTP layer: dependencies, health/metrics, internal endpoints and versioned routers.", "-", "-", "-", "app.main"),
    "backend/app/api/deps.py": ("FastAPI dependencies: DB session, current Principal (authentication + per-user rate limit), permission guards, internal-token check.",
        "DF-1", "request headers", "DB session, Principal", "all routers"),
    "backend/app/api/health.py": ("Liveness, readiness (database+pgvector+migration, Redis, object storage, MCP) and Prometheus /metrics.",
        "DF-9", "-", "health JSON, metrics text", "Docker healthchecks, NGINX, admin overview, Prometheus"),
    "backend/app/api/internal.py": ("Internal endpoint serving the dashboard-managed CMS mapping to the MCP server (internal token; not routed by NGINX).",
        "DF-8 -> DF-3", "X-Internal-Token", "CMS config in MCP mapping format", "mcp-server ConfigProvider"),
    "backend/app/api/v1/__init__.py": ("Version 1 REST routers.", "-", "-", "-", "app.main"),
    "backend/app/api/v1/auth.py": ("Auth endpoints: local login, /auth/me, dev-only demo token.",
        "DF-1", "credentials / persona", "access tokens, identity", "admin dashboard, demo page"),
    "backend/app/api/v1/chat.py": ("Chat endpoints: blocking chat, SSE streaming (queue -> event stream, keep-alives, disconnect handling) and cancellation.",
        "DF-2 entry point", "ChatRequest", "ChatResponse / text/event-stream", "widget (via Rails or directly), admin assistant"),
    "backend/app/api/v1/conversations.py": ("Conversation list/create/get/rename/archive/delete and message feedback, with ownership checks.",
        "DF-2", "conversation ids, feedback", "conversation/message JSON", "widget history, admin Conversations page"),
    "backend/app/api/v1/knowledge.py": ("Knowledge endpoints: multi-file TXT upload, document list/detail, reindex, delete, retrieval testing, issue lookup.",
        "DF-4, DF-5", "multipart files, search queries", "upload results, documents, search results with relevance", "admin Knowledge page"),
    "backend/app/api/v1/reports.py": ("Report endpoints: create, list, status, cancel, retry, delete, authorized download; schedule CRUD and run-now.",
        "DF-6, DF-7", "ReportSpec / schedule definitions", "report JSON, file downloads", "admin Reports pages, widget attachments, Rails AiReportsController"),
    "backend/app/api/v1/admin.py": ("Administration API: overview, CMS connections, MCP tool discovery/testing/executions, AI providers, usage, agent executions, users/roles, feedback, audit logs, settings.",
        "DF-8, DF-9", "admin requests", "configuration + statistics (never secrets)", "admin dashboard"),
    "backend/app/api/v1/assistant.py": ("Widget configuration: welcome text, permission-filtered suggested questions, branding.",
        "DF-2", "Principal", "assistant config JSON", "chat widget, admin assistant"),
    # ------------------------------------------------------------------ agents / ai
    "backend/app/agents/__init__.py": ("LangGraph agent orchestration package.", "DF-2", "-", "-", "services/chat.py"),
    "backend/app/agents/intents.py": ("Intent model (support/operations/diagnostics/report/general), mode/capability mapping and the rule-based classifier.",
        "DF-2 (classify step)", "user text, page context", "IntentClassification", "agents/orchestrator.py, ai/mock.py"),
    "backend/app/agents/orchestrator.py": ("LangGraph state graph: classify -> retrieve | agent<->tools [-> diagnostics_knowledge] | report_workflow -> answer -> validate, with limits, streaming events and fallbacks.",
        "DF-2 (core), uses DF-3, DF-5, DF-6", "text, history, verified context", "AgentResult (answer, sources, tool activity, reports) + SSE events", "services/chat.py"),
    "backend/app/agents/prompts.py": ("System prompts and task prompts (security rules, citation rules, classification, report spec, narrative).",
        "DF-2, DF-6", "capability, context", "prompt strings", "agents/orchestrator.py, reporting/service.py"),
    "backend/app/agents/tools.py": ("Unified tool registry (MCP CMS tools + internal tools) and the secure ToolExecutor: allowlist, permission, schema validation, timeout, audit.",
        "DF-2 -> DF-3, DF-5, DF-6", "ToolCall from the LLM", "ToolOutcome, tool_executions rows, sources", "agents/orchestrator.py, api/v1/admin.py (tool tester)"),
    "backend/app/ai/__init__.py": ("LLM abstraction package (LiteLLM gateway + deterministic mock).", "DF-2, DF-6", "-", "-", "agents, reporting"),
    "backend/app/ai/types.py": ("Provider-neutral LLM types: messages, tool calls/specs, responses, usage and the usage recorder.",
        "DF-2, DF-6, DF-9", "-", "dataclasses", "ai/gateway.py, ai/mock.py, agents"),
    "backend/app/ai/gateway.py": ("LiteLLM-based LLM gateway (OpenAI, Anthropic, Gemini, Ollama, OpenAI-compatible): streaming, tool calling, structured output, usage/cost, optional fallback; provider resolution from DB or env.",
        "DF-2, DF-6", "LLMMessages, tools, schema", "LLMResponse (+ streamed deltas)", "agents/orchestrator.py, reporting/service.py, api/v1/admin.py"),
    "backend/app/ai/mock.py": ("Deterministic mock LLM (dev/tests): rule-based classification and tool planning, grounded answers from sources/tool results, template report narrative, streaming.",
        "DF-2, DF-6 (mock mode)", "messages + hints", "LLMResponse", "ai/gateway.build_llm_client when LLM_PROVIDER=mock"),
    # ------------------------------------------------------------------ mcp client
    "backend/app/mcp/__init__.py": ("MCP client package.", "DF-3", "-", "-", "agents, reporting, services"),
    "backend/app/mcp/client.py": ("MCP 2.x client over Streamable HTTP: tool discovery (cached) and tool calls carrying the service token and a signed user assertion; maps tool errors to codes.",
        "DF-3", "tool name, arguments, Principal", "structured tool results / McpToolError", "agents/tools.py, services/chat.py, reporting/collector.py, workers/tasks.py"),
    # ------------------------------------------------------------------ rag
    "backend/app/rag/__init__.py": ("Retrieval-augmented generation package (parse, chunk, embed, ingest, retrieve).", "DF-4, DF-5", "-", "-", "API, agents, workers"),
    "backend/app/rag/parser.py": ("Parses support TXT files: structured ISSUE_ID/TITLE/... sections or free-form headings; extracts error codes.",
        "DF-4 (parse step)", "TXT text", "ParsedDocument (issues / sections)", "rag/ingestion.py, agents/intents.py"),
    "backend/app/rag/chunker.py": ("Issue-aware chunking that keeps symptoms, causes and resolution together and repeats the issue header in every chunk.",
        "DF-4 (chunk step)", "ParsedDocument", "Chunk list", "rag/ingestion.py"),
    "backend/app/rag/embeddings.py": ("Embedding providers (Sentence Transformers, default BAAI/bge-m3; hash mock), dimension validation and active-model registration.",
        "DF-4 (embed step), DF-5 (query embedding)", "texts", "normalised vectors, EmbeddingModel row", "rag/ingestion.py, rag/retrieval.py, bootstrap.py"),
    "backend/app/rag/ingestion.py": ("Upload validation, duplicate detection, versioning, indexing (issues/chunks/embeddings, version activation), deletion and embedding backfill.",
        "DF-4", "uploaded bytes / version id", "knowledge_* rows, indexed status", "api/v1/knowledge.py, workers/tasks.py, bootstrap.py"),
    "backend/app/rag/retrieval.py": ("Hybrid retrieval: vector (HNSW) + full-text + exact error code, metadata filters, reciprocal rank fusion, optional rerank, relevance gate, retrieval logs.",
        "DF-5", "query, filters", "ranked RetrievedChunk list with relevance verdicts", "agents/tools.py, api/v1/knowledge.py"),
    # ------------------------------------------------------------------ reporting
    "backend/app/reporting/__init__.py": ("Report generation package (spec, collection, analytics, rendering, lifecycle).", "DF-6", "-", "-", "API, agents, workers"),
    "backend/app/reporting/spec.py": ("Validated ReportSpec (types, period, sites, formats, SLA) and natural-language spec extraction heuristics.",
        "DF-6 (specification step)", "form JSON or chat text", "ReportSpec", "api/v1/reports.py, agents, workers/scheduling.py"),
    "backend/app/reporting/collector.py": ("Collects devices, sites, incidents and availability for the period and previous period through MCP as the report owner; produces data-quality notes.",
        "DF-6 (collection step) via DF-3", "ReportSpec, Principal", "ReportData", "reporting/service.py, agents/tools.py"),
    "backend/app/reporting/analytics.py": ("Authoritative Pandas metrics: availability, uptime/downtime, incidents, resolution rate, MTTR, MTBF, SLA compliance, comparisons, recurring issues, findings.",
        "DF-6 (analytics step)", "PeriodData", "Kpis / Analysis", "reporting/service.py, agents/tools.py"),
    "backend/app/reporting/charts.py": ("Charts: interactive Plotly for HTML reports, static SVG for PDF.",
        "DF-6 (render step)", "analysis dict", "HTML/SVG fragments", "reporting/renderers.py"),
    "backend/app/reporting/renderers.py": ("Renders reports to PDF (Jinja2 + WeasyPrint), Excel (OpenPyXL with native charts, formula-safe cells) and HTML.",
        "DF-6 (render step)", "report document dict", "file bytes", "reporting/service.py"),
    "backend/app/reporting/service.py": ("Report lifecycle: create/authorize/enqueue, cancel, retry, and the generation pipeline (collect -> snapshot -> analytics -> resolutions -> narrative -> render -> store).",
        "DF-6 (core)", "ReportSpec / report+run ids", "reports, runs, snapshots, files in object storage", "api/v1/reports.py, agents/tools.py, workers"),
    # ------------------------------------------------------------------ workers
    "backend/app/workers/__init__.py": ("Celery worker and scheduler package.", "DF-4, DF-6, DF-7", "-", "-", "`worker`, `scheduler` containers"),
    "backend/app/workers/celery_app.py": ("Celery application: broker/backend, queues (indexing, reports, default), reliability settings and Beat schedule.",
        "DF-4, DF-6, DF-7", "Redis broker", "queued tasks", "worker and scheduler containers, enqueue helpers"),
    "backend/app/workers/tasks.py": ("Celery tasks: document indexing (with retries), report generation, schedule dispatch, retention, stuck-job recovery.",
        "DF-4, DF-6, DF-7", "task arguments (ids)", "DB/object-storage updates", "Celery worker; enqueued by API and Beat"),
    "backend/app/workers/scheduling.py": ("Cron schedule dispatch (creates reports as the schedule owner) and data retention (reports, conversations, audit logs).",
        "DF-7", "report_schedules, retention settings", "new reports, deleted expired data", "workers/tasks.py, api/v1/reports.py"),
    "backend/migrations/env.py": ("Alembic environment: binds the sync database URL and the ORM metadata.",
        "DF-0", "DATABASE_URL", "migration context", "`alembic upgrade head` in the migrate service"),
    "backend/migrations/versions/0001_initial.py": ("Initial schema migration: all tables, pgvector/pg_trgm extensions, per-dimension HNSW partial indexes, GIN indexes.",
        "DF-0", "-", "database schema", "alembic"),
    # ------------------------------------------------------------------ backend tests
    "backend/tests/__init__.py": ("Backend test package.", "tests", "-", "-", "pytest"),
    "backend/tests/unit/__init__.py": ("Unit tests (no services required).", "tests", "-", "-", "pytest"),
    "backend/tests/integration/__init__.py": ("Integration tests (PostgreSQL/pgvector + Redis via Docker Compose).", "tests", "-", "-", "pytest"),
    "backend/tests/conftest.py": ("Test configuration: env setup, migrated test database, ASGI client with fake MCP/storage/inline Celery, user tokens, indexed samples.",
        "tests for DF-1..DF-7", "TEST_DATABASE_URL", "fixtures", "all backend tests"),
    "backend/tests/fakes.py": ("Deterministic fakes: MCP client with site enforcement and synthetic CMS data; in-memory object storage.",
        "tests for DF-3, DF-6", "-", "fake tool results / stored bytes", "tests/conftest.py"),
    "backend/tests/unit/test_rag_parsing.py": ("Verifies TXT parsing, error-code extraction, issue-aware chunking and hash embeddings.",
        "tests for DF-4", "sample texts", "assertions", "pytest"),
    "backend/tests/unit/test_security.py": ("Verifies tokens, RBAC/site filtering, prompt-injection handling, redaction, formula injection, passwords and production config validation.",
        "tests for DF-1, cross-cutting security", "-", "assertions", "pytest"),
    "backend/tests/unit/test_agents_and_llm.py": ("Verifies intent rules, report-spec heuristics/validation and mock LLM tool planning, streaming and grounded answers.",
        "tests for DF-2, DF-6", "-", "assertions", "pytest"),
    "backend/tests/unit/test_reporting.py": ("Verifies KPI formulas, missing-data handling, comparisons, findings and XLSX/HTML/PDF rendering safety.",
        "tests for DF-6", "synthetic period data", "assertions", "pytest"),
    "backend/tests/integration/test_knowledge.py": ("Verifies upload, indexing, hybrid search, relevance gate, versioning, duplicates, deletion and upload validation.",
        "tests for DF-4, DF-5", "knowledge/samples", "assertions", "pytest"),
    "backend/tests/integration/test_chat.py": ("Verifies chat modes, citations, MCP tool use, site restriction, context validation, SSE events, cancellation, conversations and injection flags.",
        "tests for DF-1, DF-2, DF-3, DF-5", "API client + fakes", "assertions", "pytest"),
    "backend/tests/integration/test_reports_admin.py": ("Verifies report generation/download/authorization, cancel/retry, schedules, Rails assertions, admin permissions, secret protection, login, health.",
        "tests for DF-1, DF-6, DF-7, DF-8", "API client + fakes", "assertions", "pytest"),
    "backend/tests/integration/test_live_mcp.py": ("Optional live test against the running mcp-server/mock-cms containers.",
        "tests for DF-3", "PMIJ_LIVE_MCP_URL", "assertions", "pytest"),
    # ------------------------------------------------------------------ mcp-server
    "mcp-server/pmij_mcp/server.py": ("MCP server (SDK 2.x MCPServer, Streamable HTTP): 14 read-only CMS tools with user authorization, site scoping/post-filtering, timeouts, structured results and audit logs; health routes; app factory.",
        "DF-3 (core)", "MCP tool calls + X-PMIJ-User-Assertion", "{data, meta} results / tool errors", "backend MCP client"),
    "mcp-server/pmij_mcp/auth.py": ("Service-token ASGI middleware and verification of backend-signed user assertions (UserContext with permissions/sites).",
        "DF-1 -> DF-3", "Authorization + assertion headers", "UserContext or 401/forbidden", "pmij_mcp/server.py"),
    "mcp-server/pmij_mcp/cms_config.py": ("Typed CMS mapping (connection, pagination, endpoints, field mappings), YAML loader, host allowlist and dashboard-override provider.",
        "DF-3, DF-8", "config/cms_mapping.yaml, backend /internal/v1/cms-config, CMS_* env", "validated CmsConfig", "pmij_mcp/adapter.py, pmij_mcp/server.py"),
    "mcp-server/pmij_mcp/adapter.py": ("Read-only CMS HTTP adapter: mapped operations only, host allowlist, safe path params, no redirects, retries, pagination and field normalisation.",
        "DF-3 (CMS access step)", "operation + canonical params", "normalised CmsResult", "pmij_mcp/server.py"),
    "mcp-server/tests/test_adapter.py": ("Verifies field mapping, pagination/auth/param mapping, retries, path injection and redirect blocking, host allowlist, config validation and tool auth.",
        "tests for DF-3", "httpx MockTransport", "assertions", "pytest"),
    # ------------------------------------------------------------------ mock-cms
    "mock-cms/app/data.py": ("Deterministic synthetic CMS dataset (sites, 60 devices, incidents, availability, logs, telemetry, error scenarios), flagged as mock.",
        "DF-3 (dev data source)", "seed + current hour", "MockDataset", "mock-cms/app/main.py"),
    "mock-cms/app/main.py": ("Mock CMS JSON API (dev/test only) with API-key auth, pagination and filters, mirroring the expected Rails CMS endpoints.",
        "DF-3 (dev CMS)", "HTTP GET from the MCP adapter", "CMS-shaped JSON with _mock flags", "mcp-server adapter in development"),
    "mock-cms/tests/test_mock_cms.py": ("Verifies API-key auth, dataset size, mock flags, error scenarios, pagination, availability and determinism.",
        "tests for DF-3", "TestClient", "assertions", "pytest"),
    # ------------------------------------------------------------------ chat widget
    "chat-widget/src/index.ts": ("<pmij-chat> Web Component: UI, SSE over fetch, cancellation, history, citations, report attachments with polling, feedback, Turbo lifecycle and the global PmijChat JS API.",
        "DF-2 (client side), DF-6 (attachments)", "user input, page context, SSE events", "API requests, rendered conversation", "CMS pages (via Rails partial), demo page"),
    "chat-widget/src/markdown.ts": ("Escape-first safe Markdown renderer (tables, lists, code, safe links, [S#] citations).",
        "DF-2 (render step)", "assistant Markdown", "sanitised HTML", "widget, admin dashboard"),
    "chat-widget/src/styles.ts": ("Shadow-DOM stylesheet with configurable navy/teal branding, responsive and reduced-motion rules.",
        "DF-2 (presentation)", "brand colours", "CSS text", "chat-widget/src/index.ts"),
    "chat-widget/build.mjs": ("esbuild script producing the minified IIFE bundle, a readable bundle and the ESM sanitizer used by tests.",
        "DF-0 (build)", "src/*.ts", "dist/*.js", "npm run build (admin-frontend image)"),
    "chat-widget/tests/markdown.test.mjs": ("Verifies the Markdown sanitizer against HTML/script injection, unsafe links and rendering features.",
        "tests for DF-2 (XSS)", "dist/markdown.mjs", "assertions", "node --test"),
    # ------------------------------------------------------------------ admin frontend
    "admin-frontend/vite.config.ts": ("Vite build config (React + Tailwind v4) and dev proxy to NGINX.", "DF-0 (build)", "-", "dist/", "npm run build"),
    "admin-frontend/src/main.tsx": ("React entry point mounting the router and App.", "DF-8", "-", "DOM", "index.html"),
    "admin-frontend/src/App.tsx": ("Dashboard shell: session check, permission-filtered navigation and routes.", "DF-1, DF-8", "/auth/me", "page routing", "main.tsx"),
    "admin-frontend/src/api.ts": ("Fetch client with bearer token, SSE stream parser, authorized downloads, request ids and formatters.",
        "DF-1, DF-2, DF-6, DF-8", "API responses", "typed data / events", "all pages"),
    "admin-frontend/src/ui.tsx": ("Shared UI components (cards, badges, tables helpers, modal, bars) and the useAsync hook.", "DF-8", "-", "React components", "all pages"),
    "admin-frontend/src/pages/Login.tsx": ("Local admin sign-in form.", "DF-1", "email/password", "access token in sessionStorage", "App.tsx"),
    "admin-frontend/src/pages/Overview.tsx": ("System health and 24-hour activity overview.", "DF-9", "/admin/overview", "dashboard view", "App.tsx"),
    "admin-frontend/src/pages/Assistant.tsx": ("Inline streaming assistant with tool activity, sources, report attachments and page-context simulation.",
        "DF-2", "user input, SSE events", "rendered conversation", "App.tsx"),
    "admin-frontend/src/pages/Conversations.tsx": ("Conversation browser (own or all users, audited) with message details.", "DF-2", "/conversations", "views", "App.tsx"),
    "admin-frontend/src/pages/Knowledge.tsx": ("Knowledge document upload/status/versions/reindex/delete and retrieval testing with relevance signals.",
        "DF-4, DF-5", "files, queries", "upload/search results", "App.tsx"),
    "admin-frontend/src/pages/Integrations.tsx": ("CMS connection mapping editor/test and MCP tool discovery, testing and execution log.",
        "DF-3, DF-8", "mapping JSON, tool args", "saved config, tool results", "App.tsx"),
    "admin-frontend/src/pages/Providers.tsx": ("AI provider configuration/test and AI usage, latency and agent-execution statistics.",
        "DF-8, DF-9", "provider settings", "saved providers, statistics", "App.tsx"),
    "admin-frontend/src/pages/Reports.tsx": ("Report form, list with progress/cancel/retry/download/details, and schedule management.",
        "DF-6, DF-7", "report spec, schedules", "queued reports, files", "App.tsx"),
    "admin-frontend/src/pages/Users.tsx": ("User management (roles, sites, status, passwords) and role-permission editing.", "DF-1, DF-8", "user edits", "saved users/roles", "App.tsx"),
    "admin-frontend/src/pages/Governance.tsx": ("Feedback review, audit-log browser and runtime settings editor.", "DF-8, DF-9", "filters, settings", "views, saved settings", "App.tsx"),
    # ------------------------------------------------------------------ rails
    "integrations/ruby-on-rails/app/services/pmij_ai_token_service.rb": ("Issues 60-second HS256 user assertions (user, mapped roles, permitted sites) trusted by the AI backend.",
        "DF-1", "current_user", "signed JWT", "PmijAiService"),
    "integrations/ruby-on-rails/app/services/pmij_ai_service.rb": ("Server-side HTTP client to the AI API with path allowlist, assertion header, JSON, SSE streaming and downloads.",
        "DF-1, DF-2, DF-6", "controller calls", "AI API responses / streamed chunks", "AiChatController, AiReportsController"),
    "integrations/ruby-on-rails/app/controllers/ai_chat_controller.rb": ("Rails gateway for chat: session auth, CSRF, CMS-side context authorization, JSON and SSE forwarding, conversations, feedback, config.",
        "DF-2 (gateway), DF-1", "browser requests /ai/*", "proxied JSON / SSE", "routes.rb"),
    "integrations/ruby-on-rails/app/controllers/ai_reports_controller.rb": ("Rails gateway for reports: list, create, status, cancel and authorized streamed downloads.",
        "DF-6 (gateway)", "browser requests /ai/reports*", "proxied JSON / files", "routes.rb"),
    "integrations/ruby-on-rails/config/routes.rb": ("Rails routes for the /ai gateway.", "DF-2, DF-6", "-", "route table", "Rails router"),
    "integrations/ruby-on-rails/app/views/shared/_pmij_chat.html.erb": ("Layout partial embedding the widget with page context meta tag and Turbo permanence.",
        "DF-2 (client bootstrap)", "page objects (device/site/incident)", "widget markup", "application layout"),
    # ------------------------------------------------------------------ e2e & scripts
    "e2e/conftest.py": ("Playwright fixtures: base URL and admin credentials.", "tests (E2E)", "env", "fixtures", "e2e tests"),
    "e2e/test_widget.py": ("Browser tests of the widget on the demo page: streaming + citations, context changes, tool activity, XSS, keyboard, report download.",
        "tests for DF-2, DF-6", "running stack", "assertions", "pytest-playwright"),
    "e2e/test_admin.py": ("Browser tests of the admin dashboard: login, health, navigation, retrieval testing, assistant, report form.",
        "tests for DF-1, DF-5, DF-6, DF-8", "running stack", "assertions", "pytest-playwright"),
    "infrastructure/minio/minio-init.sh": ("Creates report/document buckets and a least-privilege application user in MinIO.",
        "DF-0", "MinIO root credentials", "buckets, user, policy", "`minio-init` service"),
    "scripts/smoke-test.sh": ("Smoke test through NGINX: readiness, login, knowledge search, SSE chat, internal endpoints blocked.",
        "DF-1, DF-2, DF-5, DF-9", "running stack", "pass/fail", "make smoke"),
    "scripts/backup.sh": ("Backs up PostgreSQL and object storage buckets with checksums.", "DF-0 (operations)", ".env, running stack", "backups/<timestamp>/", "make backup"),
    "scripts/restore.sh": ("Restores a verified backup (stops app services during restore).", "DF-0 (operations)", "backup directory", "restored DB/buckets", "make restore"),
    "scripts/generate-secrets.sh": ("Prints strong random secrets for a production .env.", "DF-0", "-", "KEY=value lines", "make secrets"),
    "scripts/lock.sh": ("Regenerates uv and npm lockfiles using containers only.", "DF-0", "pyproject.toml, package.json", "uv.lock, package-lock.json", "make lock"),
    "scripts/file_definitions.py": ("Maintains the FILE DEFINITION header in every source file (this script).",
        "documentation", "mapping in this file", "updated file headers", "developers (python scripts/file_definitions.py)"),
}

STYLE = {".py": "#", ".sh": "#", ".rb": "#", ".ts": "//", ".tsx": "//", ".mjs": "//"}


def block(path: str, prefix: str) -> list[str]:
    purpose, flows, inp, out, used = D[path]
    lines = [f"{prefix} {'-' * 92}", f"{prefix} {MARK}  ({path})"]
    for label, value in (("Purpose", purpose), ("Data flow", flows), ("Input", inp), ("Output", out), ("Used by", used)):
        wrapped = textwrap.wrap(value, 82) or ["-"]
        lines.append(f"{prefix}   {label:<10}: {wrapped[0]}")
        lines += [f"{prefix}   {'':<10}  {w}" for w in wrapped[1:]]
    lines.append(f"{prefix}   See docs/data-flow.md for the diagrams of each flow.")
    lines.append(f"{prefix} {'-' * 92}")
    return lines


def strip_existing(lines: list[str], prefix: str) -> list[str]:
    for i, line in enumerate(lines[:6]):
        if MARK in line and line.lstrip().startswith(prefix):
            end = i + 1
            while end < len(lines) and not lines[end].startswith(f"{prefix} {'-' * 92}"):
                end += 1
            return lines[: i - 1] + lines[end + 1 :]
    return lines


def apply(path: str) -> None:
    file = ROOT / path
    if not file.exists():
        print(f"skip (missing): {path}")
        return
    text = file.read_text(encoding="utf-8")
    lines = text.split("\n")
    if file.suffix == ".erb":
        if MARK in lines[0]:
            end = next(i for i, ln in enumerate(lines) if ln.rstrip().endswith("%>"))
            lines = lines[end + 1 :]
        body = [ln[2:] for ln in block(path, "#")]  # no "%>" can appear in our text
        header = ["<%# " + body[0]] + ["    " + ln for ln in body[1:]]
        header[-1] += " %>"
        file.write_text("\n".join(header + lines), encoding="utf-8", newline="\n")
        return
    prefix = STYLE[file.suffix]
    lines = strip_existing(lines, prefix)
    keep: list[str] = []
    # Keep shebangs and Ruby magic comments first.
    while lines and (lines[0].startswith("#!") or lines[0].startswith("# frozen_string_literal")):
        keep.append(lines.pop(0))
    if keep and lines and lines[0].strip() == "":
        lines.pop(0)
    new = keep + ([""] if keep else []) + block(path, prefix) + lines
    file.write_text("\n".join(new), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    targets = sys.argv[1:] or list(D)
    for p in targets:
        apply(p)
    print(f"updated {len(targets)} files")
