# syntax=docker/dockerfile:1.7
# PMIJ AI backend image: used by the api, worker, scheduler and migrate services.

ARG PYTHON_IMAGE=python:3.12-slim-bookworm

# ---------------------------------------------------------------- dependencies
FROM ${PYTHON_IMAGE} AS deps
COPY --from=ghcr.io/astral-sh/uv:0.8 /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv UV_PYTHON_DOWNLOADS=never
# INSTALL_ML=true installs sentence-transformers + CPU torch (BAAI/bge-m3 embeddings, reranker).
ARG INSTALL_ML=true
# TARGETARCH is injected automatically by BuildKit: "amd64" on x86_64, "arm64" on Apple Silicon /
# Graviton. Available for future arch-specific logic if needed.
ARG TARGETARCH
WORKDIR /build
COPY pyproject.toml uv.lock ./

# Layer 1 — base deps without ML extras.  Small, fast, independent cache layer.
# Changes to ML extras do NOT invalidate this layer.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

# Layer 2 — torch only (~800 MB wheel), isolated so it survives unrelated dep changes.
# Always use the pytorch-cpu index — it has CPU-only wheels for x86_64 AND arm64.
# Never use PyPI for torch: PyPI bundles CUDA/nvidia (~500 MB of GPU deps useless on M3/no-GPU).
RUN --mount=type=cache,target=/root/.cache/uv \
    if [ "$INSTALL_ML" = "true" ]; then \
      uv pip install --python /opt/venv/bin/python "torch>=2.5.1" \
        --index-url https://download.pytorch.org/whl/cpu; \
    fi

# Layer 3 — remaining ML extras (sentence-transformers etc.).  torch is already present above.
RUN --mount=type=cache,target=/root/.cache/uv \
    if [ "$INSTALL_ML" = "true" ]; then \
      uv pip install --python /opt/venv/bin/python "sentence-transformers>=3.3.1"; \
    fi

# ---------------------------------------------------------------- runtime
FROM ${PYTHON_IMAGE} AS runtime
# WeasyPrint (Pango/HarfBuzz) + fonts for PDF rendering; tini for signal handling; ffmpeg for
# LINE/Telegram support attachments (video audio extraction, thumbnails, durations).
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz0b libharfbuzz-subset0 libfontconfig1 \
      fonts-dejavu-core fonts-liberation tini curl ffmpeg \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --home-dir /app --shell /usr/sbin/nologin app \
 && mkdir -p /models /app && chown app:app /models /app
COPY --from=deps /opt/venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    HF_HOME=/models/hf SENTENCE_TRANSFORMERS_HOME=/models/st TRANSFORMERS_NO_ADVISORY_WARNINGS=1
WORKDIR /app
COPY --chown=app:app alembic.ini ./
COPY --chown=app:app migrations ./migrations
COPY --chown=app:app app ./app
USER app
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=40s --retries=5 \
  CMD curl -fsS http://127.0.0.1:8000/health/live || exit 1
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", \
     "--forwarded-allow-ips", "*", "--timeout-graceful-shutdown", "25", "--no-server-header"]

# ---------------------------------------------------------------- tests (make test)
FROM runtime AS test
USER root
COPY --from=ghcr.io/astral-sh/uv:0.8 /uv /bin/
COPY pyproject.toml uv.lock /build/
RUN --mount=type=cache,target=/root/.cache/uv \
    cd /build && UV_PROJECT_ENVIRONMENT=/opt/venv uv sync --frozen --inexact --only-group dev --no-install-project
COPY --chown=app:app pyproject.toml ./
COPY --chown=app:app tests ./tests
USER app
CMD ["pytest", "-q"]
