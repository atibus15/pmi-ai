"""Report lifecycle: creation, authorization, generation pipeline, cancellation, retries and retention."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.prompts import NARRATIVE_PROMPT
from app.ai.gateway import build_llm_client
from app.ai.types import LLMMessage, UsageRecorder
from app.core.config import get_settings
from app.core.errors import AppError, NotFoundError, PermissionDeniedError
from app.core.logging import get_logger
from app.core.metrics import REPORTS
from app.core.storage import ObjectStorage
from app.mcp.client import McpClientProtocol
from app.models import Report, ReportFile, ReportRun, ReportSnapshot, User
from app.reporting.analytics import analyze, findings
from app.reporting.collector import collect_report_data
from app.reporting.renderers import render_html, render_pdf, render_xlsx
from app.reporting.spec import ReportSpec
from app.security.permissions import P, Principal
from app.security.sanitization import to_untrusted_json

log = get_logger(__name__)
CONTENT_TYPES = {
    "pdf": "application/pdf",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "html": "text/html; charset=utf-8",
}


class ReportCancelledError(Exception):
    pass


def _enqueue(report_id: uuid.UUID, run_id: uuid.UUID) -> str | None:
    try:
        from app.workers.tasks import generate_report_task

        result = generate_report_task.apply_async(args=[str(report_id), str(run_id)], queue="reports")
        return str(result.id)
    except Exception as exc:  # broker unavailable
        log.error("report_enqueue_failed", report_id=str(report_id), error=str(exc))
        return None


async def create_report(
    db: AsyncSession,
    principal: Principal,
    spec: ReportSpec,
    *,
    source: str = "form",
    conversation_id: uuid.UUID | None = None,
    schedule_id: uuid.UUID | None = None,
    enqueue: bool = True,
) -> Report:
    principal.require(P.REPORTS_CREATE)
    principal.filter_sites(spec.site_ids or None)  # raises if unauthorized
    settings = get_settings()
    report = Report(
        owner_id=principal.user_id,
        title=spec.display_title(),
        report_type=spec.report_type.value,
        spec=spec.model_dump(mode="json"),
        status="queued",
        progress=0,
        progress_message="Queued",
        source=source,
        conversation_id=conversation_id,
        schedule_id=schedule_id,
        expires_at=datetime.now(UTC) + timedelta(days=settings.report_retention_days),
    )
    db.add(report)
    await db.flush()
    run = ReportRun(report_id=report.id, attempt=1, status="queued")
    db.add(run)
    await db.flush()
    if enqueue:
        # Commit first so the worker can see the rows.
        await db.commit()
        task_id = _enqueue(report.id, run.id)
        run.celery_task_id = task_id
        if task_id is None:
            report.status, report.error = "failed", "Report queue unavailable"
            run.status = "failed"
    # Load the (empty) files collection explicitly: lazy loading is not possible in async code.
    await db.refresh(report, attribute_names=["files"])
    return report


async def get_report_for_user(db: AsyncSession, principal: Principal, report_id: uuid.UUID) -> Report:
    report = await db.get(Report, report_id)
    if report is None:
        raise NotFoundError("Report not found")
    if report.owner_id != principal.user_id and not principal.has(P.REPORTS_READ_ALL):
        raise NotFoundError("Report not found")  # do not reveal existence
    return report


async def cancel_report(db: AsyncSession, principal: Principal, report_id: uuid.UUID) -> Report:
    report = await get_report_for_user(db, principal, report_id)
    if report.status in {"completed", "failed", "cancelled"}:
        raise AppError(f"Report is already {report.status}")
    report.status = "cancelled"
    report.progress_message = "Cancelled by user"
    run = (await db.execute(select(ReportRun).where(ReportRun.report_id == report.id).order_by(ReportRun.created_at.desc()))).scalars().first()
    if run is not None:
        run.status = "cancelled"
        if run.celery_task_id:
            try:
                from app.workers.celery_app import celery_app

                celery_app.control.revoke(run.celery_task_id)
            except Exception as exc:
                log.warning("revoke_failed", error=str(exc))
    return report


async def retry_report(db: AsyncSession, principal: Principal, report_id: uuid.UUID) -> Report:
    report = await get_report_for_user(db, principal, report_id)
    if report.status not in {"failed", "cancelled"}:
        raise AppError("Only failed or cancelled reports can be retried")
    attempts = len((await db.execute(select(ReportRun).where(ReportRun.report_id == report.id))).scalars().all())
    report.status, report.progress, report.progress_message, report.error = "queued", 0, "Queued (retry)", None
    run = ReportRun(report_id=report.id, attempt=attempts + 1, status="queued")
    db.add(run)
    await db.flush()
    await db.commit()
    run.celery_task_id = _enqueue(report.id, run.id)
    return report


async def _documented_resolutions(db: AsyncSession, codes: list[str]) -> list[dict[str, Any]]:
    from app.models import KnowledgeDocument, KnowledgeDocumentVersion, KnowledgeIssue

    out: list[dict[str, Any]] = []
    for code in codes[:6]:
        row = (
            await db.execute(
                select(KnowledgeIssue, KnowledgeDocument, KnowledgeDocumentVersion)
                .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeIssue.document_id)
                .join(KnowledgeDocumentVersion, KnowledgeDocumentVersion.id == KnowledgeIssue.version_id)
                .where(KnowledgeIssue.is_current.is_(True), KnowledgeIssue.error_codes.contains([code]),
                       KnowledgeDocument.deleted_at.is_(None))
                .limit(1)
            )
        ).first()
        if row:
            issue, doc, ver = row
            out.append({"error_code": code, "issue_key": issue.issue_key, "title": issue.title,
                        "resolution": issue.resolution, "filename": doc.filename, "version": ver.version})
    return out


def _recommendations(analysis: dict[str, Any], resolutions: list[dict[str, Any]], spec: ReportSpec) -> list[dict[str, Any]]:
    recs: list[dict[str, Any]] = []
    counts = {c["error_code"]: c["incidents"] for c in analysis["error_code_table"]}
    for r in resolutions:
        recs.append({"documented": True, "text": f"For {r['error_code']} ({counts.get(r['error_code'], 0)} incidents) apply "
                     f"documented resolution {r['issue_key']} — {r['title']} (source: {r['filename']} v{r['version']})."})
    documented_codes = {r["error_code"] for r in resolutions}
    undocumented = [c["error_code"] for c in analysis["error_code_table"][:5] if c["error_code"] not in documented_codes]
    if undocumented:
        recs.append({"documented": False, "text": "No documented procedure exists for " + ", ".join(undocumented)
                     + "; consider creating knowledge base entries after root cause analysis."})
    if analysis["recurring"]:
        recs.append({"documented": False, "text": f"Investigate the {len(analysis['recurring'])} recurring device/fault "
                     "combinations for hardware replacement or configuration drift."})
    k = analysis["kpis"]
    if k.get("availability_pct") is not None and k["availability_pct"] < spec.sla_target:
        recs.append({"documented": False, "text": "Prioritise the SLA-breaching devices listed above; availability is below target."})
    return recs


async def _narrative(db: AsyncSession, doc_hints: dict[str, Any], recorder: UsageRecorder) -> tuple[str, str]:
    from app.ai.mock import mock_narrative

    try:
        client = await build_llm_client(db, recorder=recorder)
        payload = to_untrusted_json("computed_metrics", doc_hints, max_chars=6000)
        resp = await client.complete(
            [LLMMessage("system", NARRATIVE_PROMPT), LLMMessage("user", payload)],
            purpose="report_narrative", max_tokens=500, hints=doc_hints,
        )
        text = (resp.content or "").strip()
        if text:
            return text, "template" if resp.provider == "mock" else "ai"
    except Exception as exc:
        log.warning("narrative_failed", error=str(exc)[:200])
    return mock_narrative(doc_hints), "template"


async def _progress(db: AsyncSession, report: Report, pct: int, msg: str) -> None:
    await db.refresh(report, attribute_names=["status"])
    if report.status == "cancelled":
        raise ReportCancelledError()
    report.progress, report.progress_message = pct, msg
    await db.commit()


async def principal_for_user(db: AsyncSession, user_id: uuid.UUID) -> Principal:
    from app.services.auth import principal_from_user

    user = await db.get(User, user_id)
    if user is None or not user.is_active:
        raise PermissionDeniedError("Report owner is not active")
    return principal_from_user(user)


async def run_report(
    db: AsyncSession, report_id: uuid.UUID, run_id: uuid.UUID, mcp: McpClientProtocol, storage: ObjectStorage
) -> None:
    settings = get_settings()
    report = await db.get(Report, report_id)
    run = await db.get(ReportRun, run_id)
    if report is None or run is None:
        raise NotFoundError("Report or run not found")
    if report.status == "cancelled":
        return
    owner_id = report.owner_id
    started = time.perf_counter()
    report.status, run.status, run.started_at = "running", "running", datetime.now(UTC)
    await db.commit()
    recorder = UsageRecorder()
    try:
        principal = await principal_for_user(db, report.owner_id)
        principal.require(P.REPORTS_CREATE)
        spec = ReportSpec.model_validate(report.spec)
        await _progress(db, report, 10, "Collecting CMS data")
        data = await collect_report_data(spec, principal, mcp)

        await _progress(db, report, 40, "Validating data and calculating metrics")
        analysis_obj = analyze(data.current, data.previous, spec)
        analysis = analysis_obj.to_dict()
        analysis["incidents"] = analysis_obj.incidents
        found = findings(analysis_obj, spec)

        snapshot_payload = {"spec": spec.model_dump(mode="json"), "data": data.to_dict(), "metrics": analysis["kpis"]}
        raw = json.dumps(snapshot_payload, default=str, sort_keys=True).encode()
        digest = hashlib.sha256(raw).hexdigest()
        snap_key = f"reports/{report.id}/runs/{run.id}/snapshot.json"
        await storage.aput_bytes(settings.s3_bucket_reports, snap_key, raw, "application/json")
        counts = {"devices": len(data.current.devices), "incidents": len(data.current.incidents),
                  "availability_rows": len(data.current.availability)}
        db.add(ReportSnapshot(report_id=report.id, run_id=run.id, storage_key=snap_key, content_hash=digest,
                              record_counts=counts, metrics=analysis["kpis"], data_quality=data.quality_notes))

        await _progress(db, report, 55, "Retrieving documented resolutions")
        top_codes = [c["error_code"] for c in analysis["error_code_table"]]
        resolutions = await _documented_resolutions(db, top_codes)

        await _progress(db, report, 65, "Writing narrative")
        period = f"{spec.period_start} to {spec.period_end}"
        hints = {"title": f"{spec.display_title()} ({period})", "kpis": analysis["kpis"],
                 "previous": analysis["previous"] or {}, "top_error_codes": analysis["kpis"]["top_error_codes"],
                 "findings": found, "data_quality": data.quality_notes}
        summary, narrative_source = (await _narrative(db, hints, recorder)) if spec.include_narrative else ("", "none")

        doc = {
            "report_id": str(report.id), "title": spec.display_title(), "period": period,
            "scope": ", ".join(spec.site_ids) if spec.site_ids else "All permitted sites",
            "generated_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"), "is_mock": data.is_mock,
            "summary": summary, "narrative_source": narrative_source, "analysis": analysis, "findings": found,
            "resolutions": resolutions, "recommendations": _recommendations(analysis, resolutions, spec),
            "data_quality": data.quality_notes, "sla_target": spec.sla_target, "snapshot_hash": digest,
            "record_counts": ", ".join(f"{k}: {v}" for k, v in counts.items()),
            "references": [f"{r['issue_key']} ({r['filename']} v{r['version']})" for r in resolutions],
        }
        renderers = {"pdf": render_pdf, "xlsx": render_xlsx, "html": render_html}
        step = 30 // max(1, len(spec.formats))
        pct = 70
        slug = spec.report_type.value
        for fmt in spec.formats:
            await _progress(db, report, pct, f"Rendering {fmt.upper()}")
            content = renderers[fmt](doc)
            filename = f"pmij-{slug}-{spec.period_start}-{spec.period_end}.{fmt}"
            key = f"reports/{report.id}/runs/{run.id}/{filename}"
            await storage.aput_bytes(settings.s3_bucket_reports, key, content, CONTENT_TYPES[fmt])
            db.add(ReportFile(report_id=report.id, run_id=run.id, format=fmt, filename=filename,
                              content_type=CONTENT_TYPES[fmt], storage_key=key, size_bytes=len(content),
                              sha256=hashlib.sha256(content).hexdigest()))
            pct += step
        report.status, report.progress, report.progress_message = "completed", 100, "Completed"
        run.status = "completed"
        run.metrics = {"kpis": analysis["kpis"], "llm_tokens": recorder.total_tokens}
        REPORTS.labels("completed").inc()
    except ReportCancelledError:
        run.status = "cancelled"
        REPORTS.labels("cancelled").inc()
    except Exception as exc:
        await db.rollback()
        report = await db.get(Report, report_id)
        run = await db.get(ReportRun, run_id)
        assert report is not None and run is not None
        report.status, report.error = "failed", f"{type(exc).__name__}: {str(exc)[:500]}"
        report.progress_message = "Failed"
        run.status, run.error = "failed", report.error
        REPORTS.labels("failed").inc()
        log.exception("report_failed", report_id=str(report_id))
        raise
    finally:
        final_run = await db.get(ReportRun, run_id)
        if final_run is not None:
            final_run.finished_at = datetime.now(UTC)
            final_run.duration_ms = (time.perf_counter() - started) * 1000
        from app.services.usage import persist_usage

        await persist_usage(db, recorder, user_id=owner_id, request_id=f"report:{report_id}")
        await db.commit()
