# syntax=docker/dockerfile:1.7
FROM python:3.12-slim-bookworm AS deps
COPY --from=ghcr.io/astral-sh/uv:0.8 /uv /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv UV_PYTHON_DOWNLOADS=never
WORKDIR /build
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project

FROM python:3.12-slim-bookworm AS runtime
RUN apt-get update && apt-get install -y --no-install-recommends tini curl && rm -rf /var/lib/apt/lists/* \
 && groupadd --system --gid 10003 cms && useradd --system --uid 10003 --gid cms --home-dir /app --shell /usr/sbin/nologin cms
COPY --from=deps /opt/venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY --chown=cms:cms app ./app
USER cms
EXPOSE 8090
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=5 CMD curl -fsS http://127.0.0.1:8090/health || exit 1
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8090", "--no-server-header"]

FROM runtime AS test
USER root
COPY --from=ghcr.io/astral-sh/uv:0.8 /uv /bin/
COPY pyproject.toml uv.lock /build/
RUN cd /build && UV_PROJECT_ENVIRONMENT=/opt/venv uv sync --frozen --inexact --only-group dev --no-install-project
COPY --chown=cms:cms pyproject.toml ./
COPY --chown=cms:cms tests ./tests
USER cms
CMD ["python", "-m", "pytest", "-q"]
