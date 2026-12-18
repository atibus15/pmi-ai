# REST API

Base path `/api/v1`. All endpoints except `/auth/login` (and the dev-only `/auth/dev-token`) require
`Authorization: Bearer <token>` — either a local access token (admin dashboard) or a Rails user
assertion. Interactive OpenAPI docs: `/api/docs` (non-production). Errors use
`{"error": {"code", "message", "request_id", "details?"}}`. Every response carries `X-Request-ID`.

## Chat

| Method | Path | Permission | Notes |
|---|---|---|---|
| POST | `/chat` | `chat:use` | Blocking. Body: `{message, conversation_id?, context?, request_id?}` |
| POST | `/chat/stream` | `chat:use` | Server-Sent Events (see below) |
| POST | `/chat/{request_id}/cancel` | owner | Cancels a running request (works across API workers via Redis) |

`context`: `{page?, device_id?, site_id?, incident_id?}` — identifiers are validated through MCP
with the caller's permissions; inaccessible context returns **403**.

### SSE events

| Event | Data |
|---|---|
| `status` | `{stage, message, request_id?, conversation_id?, context?, warnings?}` — first event is `stage: accepted` |
| `tool_start` | `{tool, id, arguments}` |
| `tool_complete` | `{tool, id, status: success\|error\|denied\|timeout\|invalid, summary, latency_ms}` |
| `message_delta` | `{delta}` — append to the answer |
| `sources` | `{sources: [{ref, document_title, filename, version, issue_key, issue_title, section, score, excerpt}]}` |
| `report_queued` | `{report_id, title, status, formats, period}` |
| `attachment` | `{kind: "report", report_id, title, status, progress?, files?}` |
| `error` | `{code, message}` |
| `done` | `{request_id, conversation_id, status: complete\|cancelled\|error, message}` — final persisted message |

Comment lines (`: keep-alive`) are sent every 15 s of inactivity.

## Conversations & feedback

| Method | Path | Notes |
|---|---|---|
| GET | `/conversations?limit&offset&q&archived&all` | `all=true` requires `conversations:read_all` (audited) |
| POST | `/conversations` | `{title?, context?}` |
| GET | `/conversations/{id}` | messages with sources, attachments (incl. live report status), tool activity, own feedback |
| PATCH | `/conversations/{id}` | `{title?, is_archived?}` (owner only) |
| DELETE | `/conversations/{id}` | soft delete (owner only) |
| POST | `/messages/{id}/feedback` | `{rating: 1\|-1, comment?}` |
| GET | `/assistant/config` | widget welcome text, suggested questions (filtered by permission), branding |

## Knowledge

| Method | Path | Permission |
|---|---|---|
| POST | `/knowledge/documents` (multipart `files[]`, `category?`, `product?`) | `knowledge:manage` |
| GET | `/knowledge/documents?status&q` | `knowledge:read` |
| GET | `/knowledge/documents/{id}` | versions, issues, chunks, content |
| POST | `/knowledge/documents/{id}/reindex` · `/knowledge/reindex-all` | `knowledge:manage` |
| DELETE | `/knowledge/documents/{id}` | `knowledge:manage` |
| POST | `/knowledge/search` `{query, top_k, categories?, products?, error_codes?}` | `knowledge:read` — retrieval testing; returns signals, similarity, coverage and relevance |
| GET | `/knowledge/issues?error_code=` | `knowledge:read` |

Upload results per file: `created`, `new_version`, `duplicate` (identical content already current) or `rejected`.

## Reports

| Method | Path | Notes |
|---|---|---|
| GET | `/report-templates` | report types |
| POST | `/reports` | body = `ReportSpec` (`report_type, period_start, period_end, site_ids, device_ids, formats, compare_previous, sla_target, title, focus`) → 202 |
| GET | `/reports?all&status` · `/reports/{id}` | owner, or `reports:read_all` |
| POST | `/reports/{id}/cancel` · `/reports/{id}/retry` | |
| DELETE | `/reports/{id}` | owner/admin; deletes files and snapshots |
| GET | `/reports/{id}/files/{file_id}/download` | attachment download; HTML served with a sandbox CSP |
| GET/POST | `/report-schedules` · PUT/DELETE `/report-schedules/{id}` · POST `/report-schedules/{id}/run` | `reports:schedule`; 5-field cron in UTC |

## Support desk (`/tmsupport`, LINE/Telegram tickets)

| Method | Path | Notes |
|---|---|---|
| GET | `/tmsupport/status` | bots enabled/configured, LINE webhook URL (`tmsupport:view`) |
| GET | `/tmsupport/tickets?status&platform&assigned&q` · `/tmsupport/tickets/{id}` | queue; conversation, attachments, guidance, resolution (`tmsupport:view`) |
| POST | `/tmsupport/tickets/{id}/reply` · `/close` (`resolution`) · `/reopen` | sent to the client through the bot, translated (`tmsupport:reply`) |
| POST | `/tmsupport/tickets/{id}/assign` | `assignee_id` = a specialist/admin bot user (`tmsupport:manage`) |
| GET | `/tmsupport/attachments/{id}/content` | download (`tmsupport:view`, audited) |
| GET/POST | `/tmsupport/accounts` · PATCH/DELETE `/tmsupport/accounts/{platform}/{user_id}` | bot accounts; `.env` admins are read-only (`tmsupport:manage`) |
| POST | `/tmsupport/registrations/{id}/approve` (`role`) · `/reject` | access requests (`tmsupport:manage`) |
| GET | `/tmsupport/me` | my bound Telegram/LINE accounts (`tmsupport:view`) |
| POST | `/tmsupport/me/link-code` (`platform`) | one-time code for `/link CODE` in the bot (10 min, single use) |
| DELETE | `/tmsupport/me/links/{platform}` · `/tmsupport/accounts/{platform}/{user_id}/link` | unlink (own / `tmsupport:manage`) |

Outside `/api/v1`: `POST /webhooks/line` (LINE signature required) and `GET /webhooks/line/media/{token}`
(stored attachment tokens only); both return 404 unless tmsupport is enabled.

## Administration (`/admin`)

`overview`, `cms/connections` (GET, PUT `/{name}`, DELETE), `cms/test`, `mcp/tools`,
`mcp/tools/{name}/test`, `mcp/executions`, `providers` (CRUD, `test`), `usage?days=`,
`agent-executions`, `users` (GET/POST, PATCH `/{id}`), `roles` (GET, PUT `/{name}`), `feedback`
(GET, PATCH `/{id}`), `audit-logs`, `settings` (GET, PUT `/{key}`). Each requires the matching
`admin:*`, `mcp:test` or `feedback:manage` permission. No endpoint returns stored secrets.

## Auth

| Method | Path | Notes |
|---|---|---|
| POST | `/auth/login` | local users (admin dashboard), rate limited |
| POST | `/auth/refresh` | renews a local user's session (2 days from now); 403 for Rails and demo users |
| GET | `/auth/me` | identity, roles, permissions, permitted sites |
| POST | `/auth/dev-token` | **dev only** (`ENABLE_DEV_AUTH=true` and mock services allowed) — demo personas |

## Health & internal

* `GET /health/live`, `GET /health/ready` (database incl. pgvector version + migration, Redis, object storage, MCP).
* `GET /metrics` — Prometheus (internal network only; NGINX returns 404).
* `GET /internal/v1/cms-config` — MCP server fetches the dashboard-managed CMS mapping (`X-Internal-Token`; not routed by NGINX).
