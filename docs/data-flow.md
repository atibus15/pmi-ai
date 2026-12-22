# Data flow diagrams

This document explains **how data moves through the platform**. Every source file carries a
`FILE DEFINITION` header naming the flow(s) below that it belongs to (`DF-0` … `DF-10`), so you can
jump from a diagram to the code and back. Rendered SVG copies of each diagram are in
[`docs/diagrams/`](diagrams/).

| Flow | Name | One-line summary |
|---|---|---|
| [DF-0](#df-0-platform-startup) | Platform startup | Containers start in dependency order; schema, seed data and models are prepared |
| [DF-1](#df-1-authentication--authorization) | Authentication & authorization | Who is the user, what may they do, which sites may they see |
| [DF-2](#df-2-chat-request) | Chat request | Question → orchestrator → tools/knowledge → streamed answer → stored conversation |
| [DF-3](#df-3-live-cms-data-via-mcp) | Live CMS data via MCP | Tool call → MCP server → CMS API → normalised, site-filtered data |
| [DF-4](#df-4-knowledge-ingestion) | Knowledge ingestion | TXT upload → parse → chunk → embed → searchable |
| [DF-5](#df-5-knowledge-retrieval-hybrid-rag) | Knowledge retrieval | Query → vector + full-text + error code → fused → relevance gate → citations |
| [DF-6](#df-6-report-generation) | Report generation | Spec → Celery → CMS data → Pandas metrics → narrative → PDF/Excel/HTML |
| [DF-7](#df-7-scheduling--retention) | Scheduling & retention | Cron schedules create reports; old data is purged |
| [DF-8](#df-8-administration--configuration) | Administration & configuration | Admin changes CMS mappings, providers, users, settings |
| [DF-9](#df-9-observability--audit) | Observability & audit | Logs, metrics, usage, tool executions, audit trail |
| [DF-10](#df-10-linetelegram-support-tickets-tmsupport) | LINE/Telegram support tickets | Bot message → translated ticket → automatic guidance → staff reply (bot or Support desk) |

---

## Level 0 — system context

The platform as one process, with everything outside it.

```mermaid
flowchart LR
    U["CMS user<br/>(browser)"]
    A["Administrator<br/>(browser)"]
    R["Ruby on Rails CMS<br/>(existing system)"]
    C["CMS JSON API<br/>(devices, sites, incidents, metrics)"]
    L["LLM provider<br/>(OpenAI / Anthropic / Gemini / Ollama / local)"]
    K["Support engineers<br/>(TXT knowledge files)"]
    P(("PMIJ AI<br/>platform"))

    U -- "questions, page context" --> R
    R -- "session-authenticated request + signed user assertion" --> P
    P -- "streamed answers, citations, report files" --> R
    R -- "answers, downloads" --> U
    A -- "configuration, uploads, report requests" --> P
    P -- "dashboards, statistics, audit logs" --> A
    K -- "TXT documents" --> A
    P -- "read-only queries" --> C
    C -- "operational data" --> P
    P -- "prompts with untrusted data wrapped" --> L
    L -- "completions, tool calls" --> P
```

## Level 1 — processes and data stores

Processes are circles, data stores are cylinders, external parties are rectangles. Logging,
metrics and audit (P9) touch every process and are shown separately in [DF-9](#df-9-observability--audit).

```mermaid
flowchart LR
    UB["User browser<br/>chat widget"] -- "question + page context" --> RC["Rails CMS<br/>gateway"]
    RC -- "request + signed user assertion" --> P1(("P1<br/>Authenticate<br/>& authorize"))
    AB["Admin browser<br/>dashboard"] -- "login, config, uploads,<br/>report requests" --> P1

    P1 -- "Principal: roles,<br/>permissions, sites" --> P2(("P2<br/>Orchestrate chat<br/>LangGraph"))
    P1 -- "Principal" --> P8(("P8<br/>Administer"))
    P1 -- "Principal" --> P4(("P4<br/>Ingest<br/>knowledge"))
    P1 -- "Principal" --> P6(("P6<br/>Generate<br/>reports"))

    P2 -- "question" --> P5(("P5<br/>Retrieve<br/>knowledge"))
    P5 -- "relevant chunks" --> P2
    P2 -- "tool calls" --> P3(("P3<br/>MCP CMS<br/>tools"))
    P3 -- "site-filtered data" --> P2
    P3 -- "read-only GET" --> CMS["CMS JSON API"]
    P2 -- "prompts" --> LLM["LLM provider"]
    LLM -- "answers, tool calls" --> P2
    P2 -- "report spec" --> P6
    P2 -- "SSE answer stream" --> RC

    P6 -- "data requests as owner" --> P3
    P7(("P7<br/>Schedule<br/>& retain")) -- "scheduled spec" --> P6
    P8 -- "CMS mapping override" --> P3

    P1 --- D1[("D1 PostgreSQL<br/>users, conversations,<br/>knowledge + vectors,<br/>reports, audit")]
    P2 --- D1
    P4 --- D1
    P5 --- D1
    P6 --- D1
    P7 --- D1
    P8 --- D1
    P2 --- D2[("D2 Redis<br/>queues, rate limits,<br/>cancel flags")]
    P6 --- D2
    P4 --- D3[("D3 Object storage<br/>report files, snapshots,<br/>document archive")]
    P6 --- D3
    P4 --- D4[("D4 Model cache<br/>bge-m3 weights")]
    P5 --- D4
```

---

## DF-0 Platform startup

```mermaid
flowchart LR
    PG[("postgres<br/>+ pgvector")] --> MIG["migrate<br/>alembic upgrade head<br/>+ app.bootstrap"]
    RD[("redis")] --> API
    MN[("minio")] --> MI["minio-init<br/>buckets + app user"]
    MIG -- "schema, roles, admin,<br/>templates, embedding model,<br/>(dev) sample docs" --> API["api"]
    MIG --> WK["worker"]
    MIG --> SC["scheduler"]
    MI --> API
    MI --> WK
    MCMS["mock-cms (dev)"] --> MCP["mcp-server"]
    API --> NG["nginx<br/>(only public port)"]
    AF["admin-frontend<br/>dashboard + widget + demo"] --> NG
```

Files: `docker-compose*.yml`, `backend/app/bootstrap.py`, `backend/migrations/*`,
`infrastructure/*`, `backend/app/core/config.py` (production refuses insecure settings).

## DF-1 Authentication & authorization

```mermaid
sequenceDiagram
    autonumber
    participant B as Browser (widget)
    participant R as Rails gateway
    participant T as PmijAiTokenService
    participant A as FastAPI deps / services.auth
    participant DB as PostgreSQL
    participant M as MCP server

    B->>R: POST /ai/chat/stream (session cookie + X-CSRF-Token)
    R->>R: authenticate_user!, verify CSRF, check page context in CMS
    R->>T: issue_for(current_user)
    T-->>R: JWT (60 s): sub, email, roles, site_ids, jti
    R->>A: POST /api/v1/chat/stream, Authorization: Bearer JWT
    A->>A: verify signature, issuer, audience, expiry, lifetime ≤ 5 min
    A->>DB: upsert user, sync roles + site access (Rails is source of truth)
    A-->>A: Principal(roles, permissions, site_ids) + rate limit
    Note over A: Every router/service checks Principal.require(permission)<br/>and can_access_site(site)
    A->>M: tool call with service token + MCP user assertion (2 min)
    M->>M: verify assertion, check permission, scope + post-filter by site
```

Admin dashboard users skip Rails: `POST /api/v1/auth/login` → Argon2 check → local access token
(2 days, renewed by `POST /api/v1/auth/refresh` on user activity).
Files: `security/tokens.py`, `security/permissions.py`, `services/auth.py`, `api/deps.py`,
`mcp-server/pmij_mcp/auth.py`, Rails `pmij_ai_token_service.rb`.

## DF-2 Chat request

```mermaid
sequenceDiagram
    autonumber
    participant W as Widget (index.ts)
    participant API as api/v1/chat.py
    participant CS as services/chat.py
    participant OR as agents/orchestrator.py
    participant TL as agents/tools.py
    participant LLM as ai/gateway.py (or mock)
    participant DB as PostgreSQL
    participant RD as Redis

    W->>API: message, conversation_id, context, request_id
    API->>CS: prepare(): sanitize text, validate context via MCP (DF-3)
    CS->>DB: create/load conversation
    API-->>W: SSE status (accepted)
    API->>CS: run() in background task
    CS->>DB: store user message, agent_execution (running)
    CS->>RD: chat:owner:{request_id}
    CS->>OR: run(text, history, context)
    OR->>OR: classify (rules, LLM if unsure)
    alt support / general (RAG mode)
        OR->>TL: search_support_knowledge (DF-5)
        OR-->>W: SSE sources
    else operations / diagnostics (agentic mode)
        loop until no tool calls or limits reached
            OR->>LLM: messages + allowed tool specs
            LLM-->>OR: tool calls
            OR->>TL: execute (allowlist, permission, schema, timeout)
            TL-->>W: SSE tool_start / tool_complete
        end
        OR->>TL: diagnostics: knowledge for found error codes
    else report (workflow mode)
        OR->>TL: generate_report (DF-6)
        TL-->>W: SSE report_queued, attachment
    end
    OR->>LLM: answer prompt (sources + tool results as untrusted data), streaming
    LLM-->>W: SSE message_delta ...
    OR->>OR: validate (citations, disclaimers)
    CS->>DB: assistant message, sources, attachments, usage, trace, audit flags
    API-->>W: SSE done (final message)
    Note over W,RD: Stop: POST /chat/{id}/cancel sets Redis flag, watcher cancels the task,<br/>partial answer stored as "cancelled"
```

### Orchestrator state graph

```mermaid
stateDiagram-v2
    [*] --> classify
    classify --> retrieve: support / general
    classify --> agent: operations / diagnostics
    classify --> report_workflow: report
    retrieve --> answer
    agent --> tools: tool calls and within limits
    tools --> agent
    agent --> diagnostics_knowledge: diagnostics, no more tool calls
    agent --> answer: operations, no more tool calls
    diagnostics_knowledge --> answer
    report_workflow --> answer
    answer --> validate
    validate --> [*]
```

## DF-3 Live CMS data via MCP

```mermaid
flowchart LR
    T["ToolExecutor<br/>agents/tools.py"] -- "name + args + Principal" --> C["McpClient<br/>mcp/client.py"]
    C -- "Streamable HTTP POST /mcp<br/>Bearer service token<br/>X-PMIJ-User-Assertion" --> MW["ServiceAuthMiddleware<br/>pmij_mcp/auth.py"]
    MW --> S["MCP tool<br/>pmij_mcp/server.py"]
    S -- "permission + site check" --> S
    S --> CFG["ConfigProvider<br/>cms_config.py"]
    CFG -- "YAML mapping or<br/>admin override (DF-8)" --> AD["CmsAdapter<br/>adapter.py"]
    AD -- "allowlisted host, mapped GET,<br/>retries, pagination" --> CMS[("CMS JSON API<br/>(mock-cms in dev)")]
    CMS -- "raw JSON" --> AD
    AD -- "field mapping → canonical records" --> S
    S -- "post-filter by permitted sites,<br/>{data, meta(mock, truncated)}" --> C
    C -- "dict or McpToolError(code)" --> T
    T -- "audit row tool_executions" --> DB[("PostgreSQL")]
    S -- "JSON audit line" --> LOG["stdout logs"]
```

## DF-4 Knowledge ingestion

```mermaid
flowchart TB
    UP["Admin uploads .txt<br/>api/v1/knowledge.py"] --> V{"decode_upload<br/>type, size, encoding,<br/>binary check"}
    V -- rejected --> RJ["result: rejected"]
    V -- ok --> H{"SHA-256 equals a<br/>current version?"}
    H -- yes --> DUP["result: duplicate"]
    H -- no --> VER["new document or new version<br/>knowledge_document_versions"]
    VER --> ARC[("Object storage<br/>document archive")]
    VER --> Q["Celery queue: indexing"]
    Q --> P["parser.py<br/>structured issues / free-form sections,<br/>error codes"]
    P --> CH["chunker.py<br/>issue-aware chunks<br/>(header repeated)"]
    CH --> E["embeddings.py<br/>bge-m3 1024-d (or hash mock)"]
    E --> ST[("PostgreSQL<br/>issues, chunks (+tsvector),<br/>chunk_embeddings (+HNSW)")]
    ST --> ACT["activate version:<br/>old chunks is_current=false"]
    ACT --> DONE["document status: indexed"]
```

## DF-5 Knowledge retrieval (hybrid RAG)

```mermaid
flowchart LR
    Q["query + filters"] --> EC["extract error codes"]
    Q --> EMB["embed query<br/>(active model)"]
    EMB --> VS["vector search<br/>HNSW cosine,<br/>same model + dimension"]
    Q --> FT["full-text search<br/>to_tsquery OR terms"]
    EC --> CODE["exact error-code match<br/>(weight ×2)"]
    VS --> RRF["reciprocal rank fusion"]
    FT --> RRF
    CODE --> RRF
    RRF --> RR["optional cross-encoder rerank"]
    RR --> GATE{"relevance gate<br/>code match / keyword coverage /<br/>similarity ≥ threshold"}
    GATE -- relevant --> CIT["sources [S1..Sn]<br/>→ answer prompt"]
    GATE -- not relevant --> NO["not citable<br/>('no documented resolution')"]
    RRF --> LOG[("retrieval_logs")]
```

## DF-6 Report generation

```mermaid
flowchart TB
    IN1["Report form<br/>(dashboard / Rails)"] --> SPEC["ReportSpec validation<br/>reporting/spec.py"]
    IN2["Chat request<br/>(report_workflow)"] --> SPEC
    IN3["Schedule (DF-7)"] --> SPEC
    SPEC --> AUTH{"reports:create +<br/>sites permitted?"}
    AUTH -- no --> DENY["403"]
    AUTH -- yes --> ROWS["reports + report_runs rows"] --> QUEUE["Celery queue: reports"]
    QUEUE --> COL["collector.py<br/>MCP as report owner (DF-3):<br/>devices, sites, incidents,<br/>availability (current + previous)"]
    COL --> SNAP[("Snapshot JSON + SHA-256<br/>object storage + report_snapshots")]
    COL --> AN["analytics.py (Pandas)<br/>availability, MTTR, MTBF,<br/>SLA, comparisons, findings"]
    AN --> RES["documented resolutions<br/>for top fault codes (D1)"]
    AN --> NAR["narrative from metrics only<br/>(LLM or template)"]
    RES --> REN["renderers.py<br/>PDF · XLSX · HTML"]
    NAR --> REN
    AN --> REN
    REN --> FILES[("Object storage<br/>report files")]
    FILES --> DL["authorized download<br/>(owner or reports:read_all)"]
    QUEUE -. "progress, cancel, retry" .-> ROWS
```

## DF-7 Scheduling & retention

```mermaid
flowchart LR
    BEAT["Celery Beat<br/>(scheduler)"] -- "every 60 s" --> DISP["dispatch_due_schedules<br/>workers/scheduling.py"]
    DISP -- "due schedules (row lock)" --> SCH[("report_schedules")]
    DISP -- "spec from template,<br/>owner's permissions" --> DF6["DF-6 report pipeline"]
    BEAT -- "daily" --> RET["apply_retention"]
    RET -- "expired reports + files,<br/>old conversations, audit logs" --> DEL[("PostgreSQL + object storage")]
    BEAT -- "every 10 min" --> REC["recover_stuck_task<br/>re-queue documents,<br/>fail stale reports"]
```

## DF-8 Administration & configuration

```mermaid
flowchart LR
    ADM["Admin dashboard"] -- "PUT /admin/cms/connections" --> CC[("cms_connections<br/>+ endpoint mappings")]
    CC -- "GET /internal/v1/cms-config<br/>(internal token, every 60 s)" --> MCPCFG["MCP ConfigProvider"]
    ENV["CMS_ALLOWED_HOSTS<br/>(env, authoritative)"] --> MCPCFG
    ADM -- "providers (env var names only)" --> PRV[("ai_providers")] --> GW["LLM gateway<br/>build_llm_client"]
    ADM -- "users, roles, sites" --> RB[("users / roles /<br/>user_site_access")] --> P1["DF-1"]
    ADM -- "settings" --> SET[("system_settings")] --> USE["widget config,<br/>retention, RAG top-k"]
    ADM -- "tool tests" --> EXEC["ToolExecutor (DF-3)"]
```

## DF-9 Observability & audit

```mermaid
flowchart LR
    REQ["every HTTP request"] --> MWR["request middleware<br/>request id, latency"] --> MET["Prometheus metrics<br/>/metrics (internal)"]
    LLMC["LLM calls"] --> USG[("ai_usage_logs<br/>tokens, latency, cost")]
    TOOLC["tool calls"] --> TE[("tool_executions")]
    CHATR["chat runs"] --> AE[("agent_executions<br/>stage trace, no reasoning")]
    SEC["logins, uploads, config changes,<br/>downloads, injection flags"] --> AU[("audit_logs<br/>(redacted)")]
    ALL["all services"] --> LOGS["JSON logs (stdout)<br/>secrets redacted"]
    MET --> PROM["Prometheus / Grafana<br/>(optional profiles)"]
    USG & TE & AE & AU --> DASH["Admin dashboard:<br/>Overview, Usage, MCP, Audit"]
```

## DF-10 LINE/Telegram support tickets (tmsupport)

Off unless `TMSUPPORT_ENABLED`. Clients write in Japanese or English; every message is stored with its translation.
Automatic guidance uses the DF-5 retriever with the relevance gate (no relevant chunk and no verified precedent →
no guidance) and is always labelled automatic; vendor staff confirm the classification.

```mermaid
flowchart LR
    TG["Telegram"] -- "getUpdates (long poll,<br/>leader api process)" --> BOT["app/tmsupport/bot.py<br/>per-user lock, one transaction"]
    LN["LINE"] -- "POST /webhooks/line<br/>(signature checked)" --> BOT
    BOT -- "OpenAI (direct)" --> TR["translation /<br/>transcription"]
    BOT --> DB[("tmsupport_* tables")]
    BOT -- "media" --> S3[("object storage<br/>tmsupport/media/")]
    BOT -- "after commit" --> G["guidance.py<br/>assess_report (DF-5 RAG +<br/>verified precedents)"]
    G --> DB
    G & BOT -- "notify (retried outbox)" --> OUT["Telegram / LINE<br/>clients and staff"]
    DESK["Support desk page<br/>tmsupport:view/reply/manage"] -- "/api/v1/tmsupport/*" --> ACT["actions.py<br/>reply, close + resolution,<br/>reopen, assign, approvals"]
    BOT --> ACT
    ACT --> DB
    ACT -- "after commit" --> OUT
    LN -- "GET /webhooks/line/media/&lt;token&gt;" --> S3
```

**Pod action buttons in the bots (2026-12-22).** When a recovery step names a KNX function that a cited source
documents and the ticket names the Pods, `tmsupport/pod_buttons.py` adds a button for each recipient whose bot account is
bound to an active dashboard user with `pod:control` (row in `tmsupport_pod_actions`). Press → confirmation in
the chat (not for volume) → `services/pod_actions.execute_bot_action` → `KnxMcpClient` → KNX MCP (same cooldown,
allowlists, no retries, one `pod.action` audit row per Pod, `channel: bot`). Unbound accounts never get them.

---

## Where each flow lives in the code

| Flow | Main files (in processing order) |
|---|---|
| DF-0 | `docker-compose*.yml` → `infrastructure/postgres/init` → `backend/migrations` → `backend/app/bootstrap.py` → `infrastructure/minio/minio-init.sh` → `backend/app/main.py` |
| DF-1 | Rails `pmij_ai_token_service.rb` → `api/deps.py` → `services/auth.py` → `security/tokens.py` → `security/permissions.py` → `mcp-server/pmij_mcp/auth.py` |
| DF-2 | `chat-widget/src/index.ts` → Rails `ai_chat_controller.rb` → `api/v1/chat.py` → `services/chat.py` → `agents/orchestrator.py` → `agents/intents.py` / `agents/tools.py` / `ai/gateway.py` → `services/serializers.py` |
| DF-3 | `agents/tools.py` → `mcp/client.py` → `pmij_mcp/auth.py` → `pmij_mcp/server.py` → `pmij_mcp/cms_config.py` → `pmij_mcp/adapter.py` → CMS (`mock-cms/app/main.py` in dev) |
| DF-4 | `api/v1/knowledge.py` → `rag/ingestion.py` → `workers/tasks.py` → `rag/parser.py` → `rag/chunker.py` → `rag/embeddings.py` → `models/knowledge.py` |
| DF-5 | `agents/tools.py` / `api/v1/knowledge.py` → `rag/retrieval.py` → `rag/embeddings.py` → `models/knowledge.py` |
| DF-6 | `api/v1/reports.py` / `agents/tools.py` → `reporting/spec.py` → `reporting/service.py` → `workers/tasks.py` → `reporting/collector.py` → `reporting/analytics.py` → `reporting/charts.py` → `reporting/renderers.py` → `core/storage.py` |
| DF-7 | `workers/celery_app.py` → `workers/tasks.py` → `workers/scheduling.py` |
| DF-8 | `admin-frontend/src/pages/*` → `api/v1/admin.py` → `api/internal.py` → `pmij_mcp/cms_config.py` |
| DF-9 | `core/logging.py`, `core/metrics.py`, `services/usage.py`, `services/audit.py`, `api/health.py`, `infrastructure/monitoring/*` |
| DF-10 | `tmsupport/telegram.py` / `tmsupport/line.py` → `tmsupport/bot.py` → `tmsupport/translation.py`, `tmsupport/media.py` → `tmsupport/actions.py` → `tmsupport/guidance.py` → `services/tmsupport.py` → `tmsupport/pod_buttons.py` → `services/pod_actions.py` → `tmsupport/delivery.py`; `api/v1/tmsupport.py` ← `admin-frontend/src/pages/SupportDesk.tsx`; `tmsupport/runtime.py` (lifespan) |

To refresh the per-file headers after adding or moving files, edit the mapping in
`scripts/file_definitions.py` and run `python scripts/file_definitions.py`.
