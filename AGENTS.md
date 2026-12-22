# AGENTS.md — guidance for AI coding agents and contributors

## Ground rules

* **Never weaken security controls to make something work**: tool allowlists, permission checks,
  site filtering, the relevance gate for citations, the production config validator, NGINX blocks on
  `/internal` and `/metrics`, and the spreadsheet formula-injection guard are all load-bearing.
* **The LLM never computes metrics.** Report numbers come from `backend/app/reporting/analytics.py`.
  ScentXP session figures come from `backend/app/reporting/sessions.py`. The raw `list_table_sessions` records
  are for the report engine only. The LLM gets computed figures through `calculate_session_metrics` and never
  receives records to count.
* **Never invent documented procedures.** Only chunks marked `relevant` by
  `app.rag.retrieval.assess_relevance` may be cited; general advice must be labelled as such.
* **No destructive CMS operations.** The MCP server is read-only by design (`EndpointConfig.method`
  is `Literal["GET"]`). Do not add restart/write tools.
  * **Scoped exception (approved by the project owner, 2026-12-10): Pod actions.** The separate KNX MCP
    service (`mcp-server/pmij_mcp/knx_server.py`, container `knx-mcp`, opt-in profile `knx`) exposes one
    tool, `pod_action`, used for the Pod action buttons in the assistant (eight KNX functions on all six
    Pods, approved 2026-12-11: reload_app, restart_pc, shutdown_pc, volume_up/down, load_aromatic/tobacco/menthol
    (2026-12-12: load_menthol replaced load_regular, as regular is the same as tobacco);
    the load functions only on Pods of the matching type (2026-12-12: 1A/1B tobacco → load_tobacco;
    2A/2B menthol → load_menthol; 3A/3B aromatic → load_aromatic), enforced in the backend and the KNX service;
    only the volume buttons may be pressed again, with a short step cooldown, and (2026-12-12) they send one
    step on click with no confirmation step (`confirm: False` in `ACTIONS`); every other function keeps the
    confirmation; shutdown_pc is offered only when
    the user's own message asks for a shutdown and its confirmation warns that the Pod stays off; when several
    or all Pods are named, one button covers them with a tick box per Pod, and the request body may only narrow
    the stored Pods, sent one by one, each audited). Keep it that way:
    only `app.services.pod_actions` calls it (via `KnxMcpClient`), and only after the user clicked an
    action button (and confirmed it, for every function except volume); never register it with the agent tool registry or let the LLM call it; keep the Pod and
    function allowlists closed, the `pod:control` permission, the separate service token and assertion
    audience (`pmij-knx-mcp`), the cooldown, no retries and the audit logging. Do not add other write tools.
  * **Pod action buttons in the LINE/Telegram bots (approved by the project owner, 2026-12-22).** Under a recovery
    step the bots may show the same KNX function buttons, decided deterministically by
    `pod_actions.bot_offers` (KNX enabled, the ticket names the Pods, the step names the function, a cited
    source documents it; shutdown only on the client's own request; load_* by Pod type). Only to a bot account
    bound (via `/link`) to an active dashboard user with `pod:control`; a button (`tmsupport_pod_actions`) belongs
    to that one account and dashboard user, and pressing it re-checks the binding, the user, the permission and
    that the ticket is open. Every function except volume asks for confirmation in the chat; several Pods get
    "All" or "Only <Pod>" (narrowing only); buttons expire after `BOT_ACTION_TTL` (60 min). Execution only through
    `pod_actions.execute_bot_action` (same `KnxMcpClient`, cooldown, no retries, audit per Pod). Never let the
    LLM or unbound accounts trigger them; `app/tmsupport/pod_buttons.py` is the only bot code that may.
* **tmsupport (LINE/Telegram support tickets)** lives in the backend (`app/tmsupport/`, tables `tmsupport_*`,
  dashboard page "Support desk", permissions `tmsupport:view|reply|manage`), off unless `TMSUPPORT_ENABLED`; all
  settings come from the root `.env` (`TMSUPPORT_*`). Telegram is long-polled and the outbox delivered by the api
  process holding the Redis lock `tmsupport:leader`; LINE calls `POST /webhooks/line`, which must keep verifying
  `X-Line-Signature`. Automatic guidance comes only from `app.services.tmsupport.assess_report` (relevance-gated:
  no relevant chunk and no verified precedent → no guidance) and is always labelled automatic; never give the
  bots CMS tools or reports, nor Pod actions beyond the approved bot buttons above, and never let the LLM answer
  clients outside that path. Translation
  (OpenAI direct) must stay a faithful conversion. LINE media URLs (`/webhooks/line/media/<token>`) resolve only
  stored attachment tokens. Bot accounts bound to a dashboard user (`app_user_id`, only via a one-time
  `/link` code proving both sides) act with that user's `tmsupport:*` permissions and lose access when the user
  is deactivated; never bind without the code (admins may only unlink). The `tmsupport/` folder is the legacy standalone bot kept for reference only (git-
  ignored: it holds live secrets and ticket data); never run or edit it — import its data with
  `python -m app.tmsupport.import_sqlite`.
* CMS responses, TXT documents and tool results are **untrusted data**: wrap them with
  `app.security.sanitization.wrap_untrusted` / `to_untrusted_json` before giving them to a model.
* Do not log or return secrets. API keys and CMS credentials are referenced by env var **name**
  (allowlisted prefixes), never stored in the database.

## Layout

| Path | Notes |
|---|---|
| `backend/app/agents/` | LangGraph orchestrator (`orchestrator.py`), intents, tool registry/executor, prompts |
| `backend/app/ai/` | LLM gateway (LiteLLM) + deterministic mock LLM |
| `backend/app/rag/` | parser, issue-aware chunker, embeddings, ingestion, hybrid retrieval |
| `backend/app/mcp/client.py` | MCP 2.x client (`mcp.Client` + `streamable_http_client`) |
| `backend/app/reporting/` | spec, collector (via MCP), analytics (Pandas), charts, renderers, service |
| `backend/app/api/` | REST + SSE routers; `deps.py` for auth/permissions |
| `backend/migrations/` | Alembic; `0001_initial` includes per-dimension HNSW partial indexes; `0002_tmsupport` support tickets; `0004_tmsupport_pod_actions` bot Pod buttons |
| `mcp-server/pmij_mcp/` | `MCPServer` tools, config/allowlist, adapter, auth |
| `mcp-server/pmij_mcp/knx_server.py` | KNX control MCP (Pod actions; scoped exception above) |
| `backend/app/services/tmsupport.py` | Incident guidance for support tickets (RAG + structured LLM + post-checks) |
| `backend/app/tmsupport/` | LINE/Telegram support bots: `bot.py` (conversation), `actions.py` (shared with the desk API), `guidance.py`, `telegram.py`, `line.py`, `runtime.py`, `import_sqlite.py` |
| `backend/app/api/v1/tmsupport.py` | Support desk API (dashboard `SupportDesk.tsx`) |
| `tmsupport/` | Legacy standalone bot, reference only (git-ignored) |
| `backend/app/services/pod_actions.py` | When to offer Pod action buttons; executes confirmed actions |
| `backend/app/tmsupport/pod_buttons.py` | Pod action buttons in the LINE/Telegram bots (bound `pod:control` accounts) |
| `mcp-server/config/cms_mapping.yaml` | **Edit this** when the real CMS API spec arrives |
| `chat-widget/src/` | Web Component; `markdown.ts` is the escape-first sanitizer |
| `admin-frontend/src/pages/` | Dashboard pages |

## Library versions that matter

* **MCP Python SDK 2.x** — `FastMCP` was renamed `MCPServer` (`mcp.server.mcpserver`); client uses
  `mcp.Client(streamable_http_client(url, http_client=httpx2.AsyncClient(...)))`; result fields are
  snake_case (`structured_content`, `is_error`, `input_schema`). Request headers in tools: `ctx.headers`.
* SQLAlchemy 2.1 async: never rely on lazy loading; load relationships explicitly
  (`selectin` or `db.refresh(obj, attribute_names=[...])`). Fetch rows *before* creating objects to
  avoid autoflush-triggered lazy loads.
* pandas 3, LangGraph 1.x, LiteLLM, FastAPI — pinned in `uv.lock`.

## Workflow

```bash
make up                 # dev stack
make test               # backend + MCP + mock CMS suites (Docker)
make test-e2e           # Playwright against the running stack
make smoke              # smoke test through NGINX
make lock               # regenerate lockfiles (Docker only)
```

* Add a migration with `alembic revision --autogenerate -m "..."` inside the backend container and
  review it (HNSW/expression indexes are not autogenerated).
* Update `docs/implementation-status.md` when you complete or change functionality, and record test
  results honestly (what ran, what passed, what was not verified).
* Keep the mock LLM deterministic — tests depend on it. Real-provider behaviour is driven by prompts
  in `app/agents/prompts.py`; the mock uses the `hints` argument.
