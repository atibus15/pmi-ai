# Security

## Identity & access

* **Rails users**: short-lived (60 s, max 5 min) HS256 assertions signed by Rails; issuer, audience,
  expiry and `jti` required. Roles and site access are re-synchronised on every request (Rails is
  the source of truth). Tested: forged signature, wrong issuer/audience, expired and over-long tokens are rejected.
* **Local users** (admin dashboard): Argon2 password hashing, password strength rules, login rate
  limits (API + NGINX), audited failures, no user enumeration by timing.
  * **Session length:** 2 days from the last user activity (`access_token_ttl_seconds` in `core/config.py`). The dashboard renews the
    access token through `POST /auth/refresh` on clicks, keys and scrolling (at most once a minute); background
    polling does not renew it. Only local users can renew: a Rails assertion is refused.
  * **Storage:** the token is in `localStorage`, so it survives closing the browser. Sign out on shared computers.
  * **Revocation:** deactivating the user ends the session at the next request. Tokens are stateless: signing out
    removes the token from the browser only, and a password change does not end existing sessions.
* **RBAC**: roles `admin`, `operator`, `support`, `viewer`; 15 permissions (see Admin → Users & roles).
* **Site-level authorization** in three layers: request context validation (403), tool executor,
  and inside every MCP tool (scoping + post-filtering; inaccessible objects return `not_found`).
* **Ownership**: conversations and reports are only visible to their owner (or audited admin
  permissions); other users receive 404.

## Model & tool safety

* The LLM can only call registered tools allowed for the capability **and** the user; arguments are
  validated against JSON schemas; there are **no** SQL, shell, file or generic HTTP tools.
* MCP/CMS access is read-only (`GET` only), host-allowlisted, path parameters validated, redirects
  not followed (SSRF).
* CMS responses, documents and tool results are wrapped in `<untrusted_data>` blocks; instruction-like
  phrases are neutralised (never echoed) and closing delimiters cannot be injected. User prompt
  injection attempts are flagged and audited (`chat.security_flag`).
* Citations only for relevance-gated sources; validator strips fake citations and labels
  unsupported "documented" claims. Model reasoning is never stored or shown — only stage summaries.
* Report metrics are computed by Pandas, not the model.

## Web security

* NGINX: only public entry point; `/internal` and `/metrics` blocked; security headers;
  request rate limits; SSE without buffering.
* Admin SPA CSP: `default-src 'self'; script-src 'self'`; `frame-ancestors 'none'`.
* API: `X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy`, restricted CORS
  (no credentials, explicit origins).
* Widget: escape-first Markdown renderer, safe link protocols (unit + E2E tested), CSRF via Rails.
* HTML report downloads are served with a sandbox CSP and `Content-Disposition: attachment`.
* Spreadsheet formula injection guard on every Excel cell.
* Uploads: extension/size/count limits, encoding and binary checks, filename sanitisation.

## Secrets

* Secrets only in environment variables / your secret manager; the database stores env var
  **names** with prefix allowlists (`CMS_*` for CMS credentials; `LLM_`, `OPENAI_`, `ANTHROPIC_`,
  `GEMINI_`, `GOOGLE_`, `OLLAMA_` for LLM keys) so dashboard admins cannot point the system at other secrets.
* Admin APIs never return secret values (`api_key_configured: true/false` only).
* Logs and audit details pass through redaction (bearer tokens, JWTs, API keys, passwords, card numbers).
* **Production refuses to start** with short/default secrets, mock LLM or embeddings, demo login,
  `CORS *` or the mock CMS (backend and MCP server).

## Data protection

* Retention jobs: reports (90 d), conversations (365 d), audit logs (730 d) — configurable.
* Cross-provider LLM fallback disabled by default; use a local model (Ollama/vLLM) for confidential data.
* Containers run as non-root with `no-new-privileges`, dropped capabilities and read-only root
  filesystems where possible; internal Docker networks for data and service traffic.

## LINE/Telegram support tickets (tmsupport)

* Off unless `TMSUPPORT_ENABLED`; all tokens come from `.env` and never appear in logs or error messages
  (Telegram URLs contain the token, so HTTP errors are reduced to the API method name).
* `POST /webhooks/line` rejects requests without a valid `X-Line-Signature` (HMAC-SHA256 with the channel
  secret, constant-time compare), is rate limited, limited to 1 MB in NGINX and ignores group/room events.
* LINE must fetch attachments over public HTTPS, so `/webhooks/line/media/<token>` serves only stored
  attachment tokens (128-bit random) with `nosniff` and a sandboxing CSP; storage keys are never exposed.
* Bot users act only through their role (configured admins, specialists, operators); the Support desk needs
  `tmsupport:view`, `tmsupport:reply` or `tmsupport:manage`; every desk action is audited.
* Automatic guidance uses only relevance-gated knowledge and verified precedents, wraps the client report as
  untrusted data and is always labelled automatic; the bots have no CMS tools, reports or Pod actions.
* Support conversations and attachments are personal data: they live in PostgreSQL and object storage under
  the same backup and access rules as the rest of the platform.
