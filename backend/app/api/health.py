# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/api/health.py)
#   Purpose   : Liveness, readiness (database+pgvector+migration, Redis, object storage, MCP) and
#               Prometheus /metrics.
#   Data flow : DF-9
#   Input     : -
#   Output    : health JSON, metrics text
#   Used by   : Docker healthchecks, NGINX, admin overview, Prometheus
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import text

from app.core.config import get_settings
from app.core.db import get_engine
from app.core.redis import get_redis
from app.core.storage import get_storage

router = APIRouter(tags=["health"])


async def _timed(name: str, coro: Any) -> tuple[str, dict[str, Any]]:
    started = time.perf_counter()
    try:
        detail = await asyncio.wait_for(coro, timeout=5)
        return name, {"status": "ok", "latency_ms": round((time.perf_counter() - started) * 1000, 1), **(detail or {})}
    except Exception as exc:
        return name, {"status": "error", "error": f"{type(exc).__name__}: {str(exc)[:160]}"}


async def _db() -> dict[str, Any]:
    async with get_engine().connect() as conn:
        await conn.execute(text("SELECT 1"))
        ext = (await conn.execute(text("SELECT extversion FROM pg_extension WHERE extname='vector'"))).scalar()
        rev = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar()
    return {"pgvector": ext, "migration": rev}


async def _redis() -> dict[str, Any]:
    await get_redis().ping()
    return {}


async def _storage() -> dict[str, Any]:
    s = get_settings()
    await asyncio.to_thread(get_storage().ping, s.s3_bucket_reports)
    return {}


async def _mcp() -> dict[str, Any]:
    from app.mcp.client import McpClient

    tools = await McpClient().list_tools(None)
    return {"tools": len(tools)}


async def readiness_checks() -> dict[str, Any]:
    results = await asyncio.gather(
        _timed("database", _db()), _timed("redis", _redis()), _timed("object_storage", _storage()), _timed("mcp_server", _mcp())
    )
    checks = dict(results)
    s = get_settings()
    return {
        "status": "ok" if all(c["status"] == "ok" for c in checks.values()) else "degraded",
        "checks": checks,
        "environment": s.environment,
        "llm": {"provider": s.llm_provider, "model": s.llm_model},
        "embeddings": {"provider": s.embedding_provider,
                       "model": "hash-ngram-v1 (mock)" if s.embedding_provider == "hash" else s.embedding_model,
                       "dimension": s.embedding_dimension},
        "mock_services": s.mock_allowed(),
    }


@router.get("/health/live")
async def live() -> dict[str, str]:
    return {"status": "alive"}


@router.get("/health/ready")
async def ready() -> JSONResponse:
    result = await readiness_checks()
    # MCP is not required for readiness of the API itself (chat degrades gracefully).
    critical = ("database", "redis")
    ok = all(result["checks"][c]["status"] == "ok" for c in critical)
    return JSONResponse(result, status_code=200 if ok else 503)


@router.get("/metrics", include_in_schema=False)
async def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
