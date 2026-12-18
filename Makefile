# PMIJ AI - common tasks. Requires Docker with Compose v2.24+.
# Cross-platform: Linux x86_64, macOS Apple Silicon (M1/M2/M3), Windows (Git Bash / WSL2).
SHELL := /bin/sh
# BuildKit must be on for --mount=type=cache and TARGETARCH injection to work.
export DOCKER_BUILDKIT       := 1
export COMPOSE_DOCKER_CLI_BUILD := 1
DEV  := docker compose -f docker-compose.yml -f docker-compose.dev.yml
PROD := docker compose -f docker-compose.yml -f docker-compose.prod.yml
TEST := $(DEV) --profile test

.PHONY: help env up down restart logs ps build test test-backend test-mcp test-mock-cms test-e2e test-all \
        lint typecheck migrate shell-api smoke prod-check prod-up prod-down backup restore lock secrets clean

help: ## Show available targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

env: ## Create .env from .env.example (development defaults)
	@test -f .env || cp .env.example .env && echo ".env ready"

up: env ## Start the development stack (mock CMS + mock LLM, no paid credentials)
	$(DEV) up --build -d
	@echo "Admin: http://localhost:$${NGINX_HTTP_PORT:-8080}/   Widget demo: http://localhost:$${NGINX_HTTP_PORT:-8080}/demo/"

down: ## Stop the development stack (keeps volumes)
	$(DEV) down

restart: ## Restart application services
	$(DEV) restart api worker scheduler mcp-server

logs: ## Follow logs (SERVICE=api to filter)
	$(DEV) logs -f --tail=200 $(SERVICE)

ps: ## Show service status
	$(DEV) ps

build: ## Build all images
	$(DEV) build

test-backend: ## Backend unit + integration tests (PostgreSQL/pgvector, Redis)
	$(TEST) build backend-test
	$(TEST) run --rm backend-test

test-mcp: ## MCP server tests
	$(TEST) build mcp-server-test
	$(TEST) run --rm mcp-server-test

test-mock-cms: ## Mock CMS tests
	$(TEST) build mock-cms-test
	$(TEST) run --rm mock-cms-test

test-e2e: ## Playwright end-to-end tests (widget + admin) against the running dev stack
	$(TEST) build e2e
	$(TEST) run --rm e2e

test: test-backend test-mcp test-mock-cms ## Run all service test suites

test-all: test test-e2e smoke ## Everything, including browser E2E and the stack smoke test

lint: ## Ruff lint for all Python services
	$(TEST) run --rm --no-deps backend-test ruff check app tests

typecheck: ## MyPy for the backend
	$(TEST) run --rm --no-deps backend-test mypy app

migrate: ## Apply database migrations + bootstrap
	$(DEV) run --rm migrate

shell-api: ## Shell in the API container
	$(DEV) exec api sh

smoke: ## Health + auth + chat smoke test through NGINX
	./scripts/smoke-test.sh

prod-check: ## Validate production configuration (Compose + refuses insecure settings)
	$(PROD) config --quiet
	$(PROD) run --rm --no-deps api python -c "from app.core.config import get_settings; s=get_settings(); print('OK:', s.environment, s.llm_provider)"

prod-up: ## Start production stack
	$(PROD) up -d --build

prod-down: ## Stop production stack
	$(PROD) down

backup: ## Back up PostgreSQL and object storage into ./backups/<timestamp>
	./scripts/backup.sh

restore: ## Restore PostgreSQL from BACKUP=./backups/<timestamp>
	./scripts/restore.sh $(BACKUP)

lock: ## Regenerate Python (uv) and npm lockfiles using Docker only
	./scripts/lock.sh

secrets: ## Print freshly generated secrets for a production .env
	./scripts/generate-secrets.sh

clean: ## Stop and REMOVE all volumes (destroys data!)
	$(DEV) down -v
