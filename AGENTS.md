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
    Pods, approved 2026-12-11: reload_app, restart_pc, shutdown_pc, volume_up/down, load_aromatic/tobacco/regular;
    the load functions only on Pods of the matching type (2026-12-12: 1A/1B tobacco or regular → load_tobacco,
    load_regular; 2A/2B menthol → none; 3A/3B aromatic → load_aromatic), enforced in the backend and the KNX service;
    only the volume buttons may be pressed again, with a short step cooldown; shutdown_pc is offered only when
    the user's own message asks for a shutdown and its confirmation warns that the Pod stays off; when several
    or all Pods are named, one button covers them with a tick box per Pod, and the request body may only narrow
    the stored Pods, sent one by one, each audited). Keep it that way:
    only `app.services.pod_actions` calls it (via `KnxMcpClient`), and only after the user confirmed an
    action button; never register it with the agent tool registry or let the LLM call it; keep the Pod and
    function allowlists closed, the `pod:control` permission, the separate service token and assertion
    audience (`pmij-knx-mcp`), the cooldown, no retries and the audit logging. Do not add other write tools.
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
| `backend/migrations/` | Alembic; `0001_initial` includes per-dimension HNSW partial indexes |
| `mcp-server/pmij_mcp/` | `MCPServer` tools, config/allowlist, adapter, auth |
| `mcp-server/pmij_mcp/knx_server.py` | KNX control MCP (Pod actions; scoped exception above) |
| `backend/app/services/pod_actions.py` | When to offer Pod action buttons; executes confirmed actions |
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
