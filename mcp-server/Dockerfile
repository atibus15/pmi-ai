# syntax=docker/dockerfile:1.7
FROM python:3.12-slim-bookworm AS deps
COPY --from=ghcr.io/astral-sh/uv:0.8 /uv /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv UV_PYTHON_DOWNLOADS=never
WORKDIR /build
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project

FROM python:3.12-slim-bookworm AS runtime
RUN apt-get update && apt-get install -y --no-install-recommends tini curl && rm -rf /var/lib/apt/lists/* \
 && groupadd --system --gid 10002 mcp && useradd --system --uid 10002 --gid mcp --home-dir /app --shell /usr/sbin/nologin mcp
COPY --from=deps /opt/venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    CMS_MAPPING_FILE=/app/config/cms_mapping.yaml MCP_PORT=8001
WORKDIR /app
COPY --chown=mcp:mcp pmij_mcp ./pmij_mcp
COPY --chown=mcp:mcp config ./config
# ScentXP session cache (named volume in Compose; created here so the volume is owned by the mcp user).
RUN mkdir -p /cache && chown mcp:mcp /cache && chmod 700 /cache
ENV SESSIONS_CACHE_DIR=/cache
USER mcp
EXPOSE 8001
HEALTHCHECK --interval=15s --timeout=5s --start-period=15s --retries=5 CMD curl -fsS http://127.0.0.1:8001/health || exit 1
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-m", "pmij_mcp.server"]

FROM runtime AS test
USER root
COPY --from=ghcr.io/astral-sh/uv:0.8 /uv /bin/
COPY pyproject.toml uv.lock /build/
RUN cd /build && UV_PROJECT_ENVIRONMENT=/opt/venv uv sync --frozen --inexact --only-group dev --no-install-project
COPY --chown=mcp:mcp pyproject.toml ./
COPY --chown=mcp:mcp tests ./tests
USER mcp
CMD ["pytest", "-q"]
