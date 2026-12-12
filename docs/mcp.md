# MCP server & CMS adapter

The MCP server (`mcp-server/`) uses the **official MCP Python SDK 2.x** (`MCPServer`) over
**Streamable HTTP** (stateless, JSON responses) at `http://mcp-server:8001/mcp`.

## Tools (all read-only)

| Tool | Permission | Notes |
|---|---|---|
| `list_devices` | `cms:read` | site/status/type/search filters, limit ≤ 500 |
| `get_device` | `cms:read` | |
| `get_device_status` | `cms:read` | state, heartbeat, error code, resource usage, open incidents |
| `get_device_logs` | `cms:diagnose` | level counts + error-code counts in `meta` |
| `get_device_metrics` | `cms:diagnose` | hourly points + min/avg/max summary |
| `get_offline_devices` | `cms:read` | |
| `list_sites` / `get_site` | `cms:read` | |
| `list_incidents` / `get_incident` | `cms:read` | date window ≤ 400 days |
| `get_incident_statistics` | `cms:read` | computed in the MCP server from permitted incidents for site-restricted users |
| `get_system_health` | `cms:read` | |
| `get_availability_metrics` | `cms:read` | daily rows + aggregate (`formula` included) |
| `get_historical_metrics` | `cms:read` | availability / downtime / incidents series |
| `list_table_sessions` | `cms:read` | ScentXP sessions. Filters: date window, `pods` (1A–3B), `pod_type`, `state`. With `include_steps` it also returns slim journey steps (labels only, no signed URLs). The CMS has no filters, so the slimmed history is cached in memory and as a gzip copy on the `mcp-cache` volume (`/cache`, about 0.3 MB; it survives restarts).

  How the cache answers:
  * **Fresh for `SESSIONS_CACHE_SECONDS`** (default 600): served from the cache without calling the CMS.
  * **Older, up to `SESSIONS_CACHE_MAX_STALE_SECONDS`** (default 3600): served at once while one background refresh runs.
  * **Concurrent callers** share one CMS call.
  * **If a refresh fails**, data up to `SESSIONS_CACHE_FALLBACK_SECONDS` old (default 86400) is served as `stale_fallback`, and reports carry a data-quality note.
  * **Separate caches per CMS:** the cache key is a hash of the CMS base URL.

  `meta.cache` gives the status, `fetched_at` and the age. Every session carries a `location`: the CMS value if it sends one, otherwise `SCENTXP_LOCATION` (default `PMI-GINZA`). There is an optional `location` filter. Site-restricted users only get sessions for locations in their sites. **Report engine only**: not offered to the LLM, which gets computed figures through `calculate_session_metrics`. |

Backend-internal tools (not on the MCP server, same executor): `search_support_knowledge`,
`get_known_issue`, `get_support_document`, `get_report_templates`, `calculate_report_metrics`,
`generate_report`, `get_report_status`, `get_report_download`.

Every tool has a typed JSON schema (from annotated signatures), validates arguments, runs under a
timeout (`MCP_TOOL_TIMEOUT_SECONDS`), returns `{"data": ..., "meta": {...mock_data, truncated, ...}}`
and writes a JSON audit line (tool, user, request id, arguments, status, latency). Errors are raised
as `"<code>: <message>"` (`forbidden`, `not_found`, `invalid_argument`, `timeout`,
`host_not_allowed`, `cms_error`) and mapped by the client.

## Authentication & authorization

1. **Service token** — every `/mcp` request needs `Authorization: Bearer $MCP_SERVICE_TOKEN`
   (ASGI middleware; 401 otherwise).
2. **User assertion** — `X-PMIJ-User-Assertion`, a 2-minute HS256 JWT signed by the backend with
   `MCP_USER_ASSERTION_SECRET` (user id, roles, permissions, permitted site ids or `*`).
3. Tools check the permission, then **site access**: requested `site_id` must be permitted;
   unrestricted queries for restricted users are scoped with `site_ids`, and **results are
   post-filtered** again. Devices/incidents/sites outside the user's scope return `not_found` (no
   existence leak).

## Configurable CMS adapter

Everything CMS-specific is in `mcp-server/config/cms_mapping.yaml`:

* `connection`: base URL, auth (`none | api_key | bearer | basic`, header, `secret_env` = **name** of a
  `CMS_*` env var), timeout, retries, page size, max pages, allowed hosts.
* `pagination`: page/per-page parameter names and the total-pages path.
* `endpoints`: per operation — `path` (with `{device_id}` style parameters), `items_path`, `entity`,
  `paginated`, and `query` (canonical → CMS parameter names). Only `GET` is allowed.
* `fields`: per entity — canonical field → dot path in the CMS JSON (`site_id: site.id`).

Adapter guarantees: only mapped operations; path parameters validated
(`^[A-Za-z0-9_.:-]{1,64}$`) and URL-encoded; unmapped query parameters dropped; host must be in
`CMS_ALLOWED_HOSTS` (env, authoritative) ∩ config `allowed_hosts`; redirects never followed; retries
with exponential backoff for timeouts/429/5xx; 401/403 → `cms_auth_error`; 404 → `not_found`.

### Adapting to the real Rails CMS API

1. The mapping's `connection` block reads `.env` through `${CMS_...}` placeholders (base URL, auth type
   and parameter, name, mock flag). Only non-secret `CMS_*` variables can be interpolated; the key is
   referenced by name (`secret_env: CMS_API_KEY`). With `query` auth the key is added to the request
   only at send time, and the `httpx`/`httpcore` loggers are kept at WARNING so it never reaches the logs.
2. For each operation set the real path, list envelope (`items_path`), parameter names and fields.
   Verified so far: `list_table_sessions` → `/api/v1/table/sessions.json` (ScentXP sessions).
3. Set `CMS_BASE_URL`, `CMS_ALLOWED_HOSTS`, `CMS_API_KEY` (or your `CMS_*` variable) in `.env`.
4. `docker compose ... up -d mcp-server`; check **Admin → CMS connection → Test connection** and
   **MCP tools → Test**.

Alternatively edit the mapping in the dashboard (**CMS connection**); the MCP server fetches the
active dashboard configuration from `/internal/v1/cms-config` every 60 s and falls back to YAML.

## Mock CMS

`mock-cms/` (dev only): 60 devices (`MOCK_CMS_DEVICE_COUNT`), 5 sites, ~120 days of incidents and
daily availability, logs and hourly telemetry generated deterministically (stable within each hour).
Every 6th device has an active fault (E-1042, E-2001, E-3107, E-4410, E-5002, E-6100, E-7203 — all
documented in `knowledge/samples/`), every 17th is in maintenance. Field names deliberately differ
from the canonical model to exercise the mapping. All records carry `"_mock": true` and responses
the `X-PMIJ-Mock-Data: true` header; the assistant and reports label such data as mock.
