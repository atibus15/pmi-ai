# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/workers/tasks.py)
#   Purpose   : Celery tasks: document indexing (with retries), report generation, schedule
#               dispatch, retention, stuck-job recovery.
#   Data flow : DF-4, DF-6, DF-7
#   Input     : task arguments (ids)
#   Output    : DB/object-storage updates
#   Used by   : Celery worker; enqueued by API and Beat
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Celery tasks. Each task runs its async body on a fresh event loop with a NullPool engine."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select

from app.core.db import worker_session
from app.core.logging import get_logger
from app.core.storage import get_storage
from app.workers.celery_app import celery_app

log = get_logger(__name__)


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


@celery_app.task(bind=True, name="app.workers.tasks.index_document_task", max_retries=3, default_retry_delay=20,
                 acks_late=True)
def index_document_task(self: Any, version_id: str) -> dict[str, int]:
    from app.rag.ingestion import index_version, mark_failed

    async def body() -> dict[str, int]:
        async with worker_session() as db:
            return await index_version(db, uuid.UUID(version_id))

    try:
        return _run(body())  # type: ignore[no-any-return]
    except Exception as exc:
        log.exception("index_failed", version_id=version_id)
        if self.request.retries >= self.max_retries:
            message = f"{type(exc).__name__}: {exc}"

            async def fail() -> None:
                async with worker_session() as db:
                    await mark_failed(db, uuid.UUID(version_id), message)

            _run(fail())
            raise
        raise self.retry(exc=exc) from exc


@celery_app.task(name="app.workers.tasks.generate_report_task", acks_late=True)
def generate_report_task(report_id: str, run_id: str) -> str:
    from app.mcp.client import McpClient
    from app.reporting.service import run_report

    async def body() -> None:
        async with worker_session() as db:
            await run_report(db, uuid.UUID(report_id), uuid.UUID(run_id), McpClient(), get_storage())

    _run(body())
    return report_id


@celery_app.task(name="app.workers.tasks.dispatch_schedules_task")
def dispatch_schedules_task() -> list[str]:
    from app.workers.scheduling import dispatch_due_schedules

    async def body() -> list[str]:
        async with worker_session() as db:
            return await dispatch_due_schedules(db)

    return _run(body())  # type: ignore[no-any-return]


@celery_app.task(name="app.workers.tasks.retention_task")
def retention_task() -> dict[str, int]:
    from app.workers.scheduling import apply_retention

    async def body() -> dict[str, int]:
        async with worker_session() as db:
            return await apply_retention(db, get_storage())

    return _run(body())  # type: ignore[no-any-return]


@celery_app.task(name="app.workers.tasks.recover_stuck_task")
def recover_stuck_task() -> dict[str, int]:
    """Re-queue documents stuck in pending/indexing (e.g. worker crash) and fail stale reports."""
    from app.models import KnowledgeDocument, Report

    async def body() -> dict[str, int]:
        cutoff = datetime.now(UTC) - timedelta(minutes=30)
        async with worker_session() as db:
            docs = (await db.execute(select(KnowledgeDocument).where(
                KnowledgeDocument.status.in_(["pending", "indexing"]), KnowledgeDocument.updated_at < cutoff,
                KnowledgeDocument.deleted_at.is_(None)))).scalars().all()
            requeue = []
            for d in docs:
                from app.models import KnowledgeDocumentVersion

                latest = (await db.execute(select(KnowledgeDocumentVersion).where(KnowledgeDocumentVersion.document_id == d.id)
                                           .order_by(KnowledgeDocumentVersion.version.desc()))).scalars().first()
                if latest:
                    d.updated_at = datetime.now(UTC)
                    requeue.append(str(latest.id))
            stale = (await db.execute(select(Report).where(Report.status.in_(["queued", "running"]),
                                                           Report.updated_at < datetime.now(UTC) - timedelta(hours=2)))).scalars().all()
            for r in stale:
                r.status, r.error, r.progress_message = "failed", "Timed out", "Failed (timeout)"
        for v in requeue:
            index_document_task.apply_async(args=[v], queue="indexing")
        return {"documents_requeued": len(requeue), "reports_failed": len(stale)}

    return _run(body())  # type: ignore[no-any-return]
