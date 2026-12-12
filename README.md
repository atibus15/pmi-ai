# PMIJ AI Support & Report Generator

AI-powered technical support, operational analysis and report generation for the PMIJ operations
CMS (Ruby on Rails). The platform answers support questions from documented knowledge (RAG with
citations), retrieves live device/site/incident data through an MCP server, diagnoses device
problems by combining both, and generates PDF / Excel / HTML reports whose metrics are computed by
Pandas — never by the LLM. It ships with an embeddable chat widget, an administration dashboard, a
Rails gateway integration, and a complete Docker deployment that runs **without paid AI credentials**.

```
Rails CMS page ── <pmij-chat> widget ── Rails gateway (/ai/*, session + CSRF + signed JWT assertion)
                                              │
                                     NGINX ── FastAPI ── LangGraph orchestrator
                                                          ├── LLM gateway (LiteLLM: OpenAI, Anthropic, Gemini, Ollama, OpenAI-compatible, mock)
                                                          ├── RAG engine (PostgreSQL + pgvector + full-text, bge-m3)  ◀── support TXT files
                                                          ├── MCP client ──(Streamable HTTP)── MCP server ── CMS JSON API (mock CMS in dev)
                                                          └── Report engine (Celery + Pandas + WeasyPrint/OpenPyXL/Plotly ──▶ MinIO/S3)
```

## Quick start (development, no credentials needed)

```bash
cp .env.example .env
docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build -d
```

First start builds the images and downloads the **BAAI/bge-m3** embedding model (~2.3 GB, cached in
the `model-cache` volume). For a faster first run without the model download, set
`INSTALL_ML=false` and `EMBEDDING_PROVIDER=hash` (deterministic mock embeddings) in `.env`.

| URL | What |
|---|---|
| http://localhost:8080/ | Admin dashboard — `admin@pmij.local` / `dev-change-me-Admin123!` |
| http://localhost:8080/demo/ | Simulated CMS page with the embedded chat widget (demo personas) |
| http://localhost:8080/health/ready | Readiness (database, Redis, object storage, MCP) |
| http://127.0.0.1:18000/api/docs | OpenAPI docs (dev only, direct API port) |

Development mode explicitly enables mock services (`ALLOW_MOCK_SERVICES=true`): the mock CMS (60
devices, 5 sites, 120 days of incidents/availability, realistic error scenarios), the deterministic
mock LLM and a demo login. Everything mock is labelled as such in answers and reports.

## Demonstration

1. Open **/demo/** (a device page for `DEV-0006`), click the launcher and try:
   * *How do I fix error E-1042?* → documented resolution with `[S1]` citations and a Sources list.
   * *Why is this device offline?* → diagnostics: live status/logs/metrics via MCP + the matching documented issue.
   * *Which devices are offline?* → live CMS data with tool-activity indicators.
   * *Generate a weekly operations report as PDF and Excel* → report progress bar, then download links.
   * Switch persona to **Operator (SITE-01, SITE-02 only)** — results are filtered to permitted sites;
     page contexts for other sites are rejected.
   * Click the page links (DEV-0002, SITE-03, Dashboard) — context follows Turbo-style navigation.
2. Sign in to the **admin dashboard**: upload `.txt` files (Knowledge base), test retrieval and relevance,
   test MCP tools, configure CMS mappings and AI providers, generate/schedule reports, manage users,
   review feedback, audit logs and usage/latency statistics.

## Tests

```bash
make test        # backend (unit + integration on pgvector), MCP server, mock CMS
make test-e2e    # Playwright: widget + admin dashboard against the running stack
make smoke       # health/auth/search/SSE smoke test through NGINX
```

See [docs/implementation-status.md](docs/implementation-status.md) for the verified results.

## Production

```bash
cp .env.production.example .env     # fill every REPLACE_ME (make secrets prints strong values)
docker compose -f docker-compose.yml -f docker-compose.prod.yml config --quiet
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
```

Production refuses to start with default/short secrets, the mock LLM, mock embeddings, dev login
or the mock CMS. Only NGINX publishes ports. **Step-by-step production guide** (prerequisites, `.env`,
real CMS mapping, LLM choice, HTTPS, verification, Rails connection, go-live checklist, upgrades and
rollback): [docs/deployment.md](docs/deployment.md).

## Documentation

| Topic | Document |
|---|---|
| **Data flow diagrams (start here to understand the process)** | [docs/data-flow.md](docs/data-flow.md) |
| Architecture & design decisions | [docs/architecture.md](docs/architecture.md) |
| REST API & SSE events | [docs/api.md](docs/api.md) |
| RAG knowledge engine | [docs/rag.md](docs/rag.md) |
| MCP server & CMS adapter | [docs/mcp.md](docs/mcp.md) |
| AI orchestration (LangGraph) & LLM gateway | [docs/ai-orchestration.md](docs/ai-orchestration.md) |
| Reports & metric formulas | [docs/reports.md](docs/reports.md) |
| Chat widget | [docs/chat-widget.md](docs/chat-widget.md) |
| Rails integration | [integrations/ruby-on-rails/README.md](integrations/ruby-on-rails/README.md) |
| Configuration reference | [docs/configuration.md](docs/configuration.md) |
| Security | [docs/security.md](docs/security.md) |
| **Deployment guide (step by step)**, backup & troubleshooting | [docs/deployment.md](docs/deployment.md) |
| Implementation status & test results | [docs/implementation-status.md](docs/implementation-status.md) |

## Repository layout

```
backend/            FastAPI app, LangGraph agents, RAG, MCP client, reporting, Celery workers, Alembic, tests
mcp-server/         MCP server (official Python SDK, Streamable HTTP) + configurable CMS adapter + mapping YAML
mock-cms/           Deterministic mock CMS JSON API (development/testing only)
chat-widget/        <pmij-chat> Web Component (TypeScript → single minified bundle), demo page
admin-frontend/     React + TypeScript + Vite + Tailwind admin dashboard (also serves the widget bundle)
integrations/ruby-on-rails/   Reference Rails gateway controllers, services, view partial, routes
knowledge/samples/  Sample support TXT documents (structured + free-form)
infrastructure/     NGINX, PostgreSQL init, MinIO init, Prometheus/Grafana
e2e/                Playwright end-to-end tests
scripts/            smoke test, backup/restore, lockfiles, secret generation
docs/               Documentation
```
