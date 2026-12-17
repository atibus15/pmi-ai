# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/main.py)
#   Purpose   : FastAPI application factory: middleware (request id, metrics, security headers),
#               error handlers, router registration, embedding-model warm-up.
#   Data flow : DF-0 entry point for DF-1/2/4/5/6/8/9
#   Input     : HTTP requests from NGINX (or Rails internally)
#   Output    : JSON / SSE responses
#   Used by   : uvicorn in the `api` container
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""FastAPI application factory."""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import health, internal
from app.api.v1 import admin, assistant, auth, chat, conversations, knowledge, pod_actions, reports, tmsupport
from app.core.config import get_settings
from app.core.db import dispose_engine
from app.core.errors import AppError
from app.core.logging import configure_logging, get_logger, request_id_var, user_id_var
from app.core.metrics import HTTP_LATENCY, HTTP_REQUESTS
from app.core.redis import close_redis
from app.tmsupport.line import router as line_webhook
from app.tmsupport.runtime import start_runtime, stop_runtime

log = get_logger("app")


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    log.info("startup", environment=settings.environment, llm=settings.llm_provider, embeddings=settings.embedding_provider)
    warmup = None
    if settings.embedding_provider == "sentence_transformers" and settings.environment != "test":
        # Load the embedding model in the background so the first query does not pay the load cost.
        import asyncio

        from app.rag.embeddings import aembed_query

        async def _warm() -> None:
            try:
                await aembed_query("warm-up")
                log.info("embedding_model_ready", model=settings.embedding_model)
            except Exception as exc:
                log.warning("embedding_warmup_failed", error=str(exc)[:200])

        warmup = asyncio.create_task(_warm())
    await start_runtime()  # LINE/Telegram support bots (only when TMSUPPORT_ENABLED)
    yield
    await stop_runtime()
    if warmup is not None and not warmup.done():
        warmup.cancel()
    await dispose_engine()
    await close_redis()
    log.info("shutdown")


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    app = FastAPI(
        title=settings.app_name,
        version="1.0.0",
        lifespan=lifespan,
        docs_url=None if settings.is_production else "/api/docs",
        redoc_url=None,
        openapi_url=None if settings.is_production else "/api/openapi.json",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_allowed_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID", "X-CSRF-Token"],
        expose_headers=["X-Request-ID"],
        max_age=600,
    )

    @app.middleware("http")
    async def request_context(request: Request, call_next):  # type: ignore[no-untyped-def]
        incoming = request.headers.get("x-request-id", "")
        rid = incoming if incoming.replace("-", "").isalnum() and 8 <= len(incoming) <= 64 else uuid.uuid4().hex
        request_id_var.set(rid)
        user_id_var.set(None)
        started = time.perf_counter()
        response = await call_next(request)
        route = request.scope.get("route")
        path = getattr(route, "path", "unmatched")
        HTTP_REQUESTS.labels(request.method, path, str(response.status_code)).inc()
        HTTP_LATENCY.labels(request.method, path).observe(time.perf_counter() - started)
        response.headers["X-Request-ID"] = rid
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Frame-Options", "DENY")
        if path not in {"/health/live", "/health/ready", "/metrics"}:
            log.info("http_request", method=request.method, path=path, status=response.status_code,
                     latency_ms=round((time.perf_counter() - started) * 1000, 1))
        return response

    @app.exception_handler(AppError)
    async def app_error(_: Request, exc: AppError) -> JSONResponse:
        return JSONResponse({"error": {"code": exc.code, "message": exc.message, "request_id": request_id_var.get()}},
                            status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [{"loc": e.get("loc"), "msg": e.get("msg"), "type": e.get("type")} for e in exc.errors()][:20]
        return JSONResponse({"error": {"code": "validation_error", "message": "Invalid request", "details": errors,
                                       "request_id": request_id_var.get()}}, status_code=422)

    @app.exception_handler(Exception)
    async def unhandled(_: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled_error", error_type=type(exc).__name__)
        return JSONResponse({"error": {"code": "internal_error", "message": "Internal server error",
                                       "request_id": request_id_var.get()}}, status_code=500)

    for r in (auth.router, chat.router, conversations.router, knowledge.router, reports.router, admin.router, assistant.router,
              pod_actions.router, tmsupport.router):
        app.include_router(r, prefix="/api/v1")
    app.include_router(health.router)
    app.include_router(internal.router)
    app.include_router(line_webhook)  # POST /webhooks/line (404 unless LINE is configured)
    return app


app = create_app()
