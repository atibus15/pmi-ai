# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/api/v1/reports.py)
#   Purpose   : Report endpoints: create, list, status, cancel, retry, delete, authorized
#               download; schedule CRUD and run-now.
#   Data flow : DF-6, DF-7
#   Input     : ReportSpec / schedule definitions
#   Output    : report JSON, file downloads
#   Used by   : admin Reports pages, widget attachments, Rails AiReportsController
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from croniter import croniter
from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from app.api.deps import DB, CurrentUser, require
from app.core.config import get_settings
from app.core.errors import AppError, NotFoundError
from app.core.storage import get_storage
from app.models import Report, ReportFile, ReportRun, ReportSchedule, ReportSnapshot
from app.reporting.service import cancel_report, create_report, get_report_for_user, retry_report
from app.reporting.spec import REPORT_TITLES, ReportSpec
from app.security.permissions import P, Principal
from app.services.audit import audit
from app.services.serializers import report_brief

router = APIRouter(tags=["reports"])
Creator = Annotated[Principal, Depends(require(P.REPORTS_CREATE))]
Scheduler = Annotated[Principal, Depends(require(P.REPORTS_SCHEDULE))]


def _report_out(r: Report) -> dict[str, Any]:
    return {**report_brief(r), "id": str(r.id), "report_type": r.report_type, "spec": r.spec, "source": r.source,
            "created_at": r.created_at, "updated_at": r.updated_at, "expires_at": r.expires_at, "error": r.error,
            "owner_id": str(r.owner_id), "schedule_id": str(r.schedule_id) if r.schedule_id else None}


@router.get("/report-templates")
async def templates(_: CurrentUser) -> list[dict[str, Any]]:
    return [{"report_type": k.value, "title": v} for k, v in REPORT_TITLES.items()]


@router.post("/reports", status_code=202)
async def create(spec: ReportSpec, db: DB, principal: Creator) -> dict[str, Any]:
    report = await create_report(db, principal, spec, source="form")
    await audit(db, action="report.create", resource_type="report", resource_id=report.id, actor_id=principal.user_id,
                details={"report_type": spec.report_type.value, "sites": spec.site_ids})
    return _report_out(report)


@router.get("/reports")
async def list_reports(
    db: DB, principal: CurrentUser, all_users: bool = Query(False, alias="all"), status: str | None = None,
    limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
) -> list[dict[str, Any]]:
    stmt = select(Report)
    if all_users:
        principal.require(P.REPORTS_READ_ALL)
    else:
        stmt = stmt.where(Report.owner_id == principal.user_id)
    if status:
        stmt = stmt.where(Report.status == status)
    rows = (await db.execute(stmt.order_by(Report.created_at.desc()).limit(limit).offset(offset))).scalars().all()
    return [_report_out(r) for r in rows]


@router.get("/reports/{report_id}")
async def get_report(report_id: uuid.UUID, db: DB, principal: CurrentUser) -> dict[str, Any]:
    report = await get_report_for_user(db, principal, report_id)
    runs = (await db.execute(select(ReportRun).where(ReportRun.report_id == report.id).order_by(ReportRun.created_at))).scalars().all()
    snaps = (await db.execute(select(ReportSnapshot).where(ReportSnapshot.report_id == report.id))).scalars().all()
    return {
        **_report_out(report),
        "runs": [{"id": str(r.id), "attempt": r.attempt, "status": r.status, "started_at": r.started_at,
                  "finished_at": r.finished_at, "duration_ms": r.duration_ms, "error": r.error} for r in runs],
        "snapshots": [{"id": str(s.id), "run_id": str(s.run_id), "content_hash": s.content_hash,
                       "record_counts": s.record_counts, "data_quality": s.data_quality, "metrics": s.metrics} for s in snaps],
    }


@router.post("/reports/{report_id}/cancel")
async def cancel(report_id: uuid.UUID, db: DB, principal: CurrentUser) -> dict[str, Any]:
    report = await cancel_report(db, principal, report_id)
    await audit(db, action="report.cancel", resource_type="report", resource_id=report.id, actor_id=principal.user_id)
    return _report_out(report)


@router.post("/reports/{report_id}/retry", status_code=202)
async def retry(report_id: uuid.UUID, db: DB, principal: Creator) -> dict[str, Any]:
    report = await retry_report(db, principal, report_id)
    return _report_out(report)


@router.delete("/reports/{report_id}", status_code=204)
async def delete(report_id: uuid.UUID, db: DB, principal: CurrentUser) -> None:
    report = await get_report_for_user(db, principal, report_id)
    if report.owner_id != principal.user_id and not principal.is_admin:
        raise NotFoundError("Report not found")
    storage, bucket = get_storage(), get_settings().s3_bucket_reports
    keys = [f.storage_key for f in report.files]
    keys += [s.storage_key for s in (await db.execute(select(ReportSnapshot).where(ReportSnapshot.report_id == report.id))).scalars()]
    for key in keys:
        try:
            await storage.adelete(bucket, key)
        except Exception:
            pass
    await db.delete(report)
    await audit(db, action="report.delete", resource_type="report", resource_id=report_id, actor_id=principal.user_id)


@router.get("/reports/{report_id}/files/{file_id}/download")
async def download(report_id: uuid.UUID, file_id: uuid.UUID, db: DB, principal: CurrentUser) -> Response:
    report = await get_report_for_user(db, principal, report_id)
    file = await db.get(ReportFile, file_id)
    if file is None or file.report_id != report.id:
        raise NotFoundError("File not found")
    if report.expires_at and report.expires_at < datetime.now(UTC):
        raise NotFoundError("Report has expired")
    data = await get_storage().aget_bytes(get_settings().s3_bucket_reports, file.storage_key)
    await audit(db, action="report.download", resource_type="report_file", resource_id=file.id, actor_id=principal.user_id,
                details={"format": file.format})
    headers = {
        "Content-Disposition": f'attachment; filename="{file.filename}"',
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
    }
    if file.format == "html":
        # HTML reports contain inline Plotly JS; sandbox them if opened from our origin.
        headers["Content-Security-Policy"] = "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:"
    return Response(content=data, media_type=file.content_type, headers=headers)


# ------------------------------------------------------------------------------------- schedules
class ScheduleIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    cron: str = Field(max_length=64, description="5-field cron expression, evaluated in UTC")
    report_type: str
    period_days: int = Field(default=7, ge=1, le=366)
    site_ids: list[str] = Field(default_factory=list)
    formats: list[str] = Field(default_factory=lambda: ["pdf", "xlsx"])
    sla_target: float = Field(default=99.0, ge=50, le=100)
    is_active: bool = True

    @field_validator("cron")
    @classmethod
    def _cron(cls, v: str) -> str:
        if not croniter.is_valid(v) or len(v.split()) != 5:
            raise ValueError("invalid cron expression")
        return v

    @field_validator("report_type")
    @classmethod
    def _type(cls, v: str) -> str:
        if v not in {t.value for t in REPORT_TITLES}:
            raise ValueError("unknown report type")
        return v


def _schedule_out(s: ReportSchedule) -> dict[str, Any]:
    return {"id": str(s.id), "name": s.name, "cron": s.cron, "timezone": s.timezone, "spec_template": s.spec_template,
            "is_active": s.is_active, "last_run_at": s.last_run_at, "next_run_at": s.next_run_at,
            "owner_id": str(s.owner_id), "created_at": s.created_at}


def _next_run(cron: str) -> datetime:
    return croniter(cron, datetime.now(UTC)).get_next(datetime)


@router.get("/report-schedules")
async def list_schedules(db: DB, principal: Scheduler) -> list[dict[str, Any]]:
    stmt = select(ReportSchedule)
    if not principal.is_admin:
        stmt = stmt.where(ReportSchedule.owner_id == principal.user_id)
    return [_schedule_out(s) for s in (await db.execute(stmt.order_by(ReportSchedule.created_at.desc()))).scalars()]


@router.post("/report-schedules", status_code=201)
async def create_schedule(body: ScheduleIn, db: DB, principal: Scheduler) -> dict[str, Any]:
    principal.require(P.REPORTS_CREATE)
    principal.filter_sites(body.site_ids or None)
    template = body.model_dump(exclude={"name", "cron", "is_active"})
    sched = ReportSchedule(owner_id=principal.user_id, name=body.name, cron=body.cron, spec_template=template,
                           is_active=body.is_active, next_run_at=_next_run(body.cron))
    db.add(sched)
    await db.flush()
    await audit(db, action="schedule.create", resource_type="report_schedule", resource_id=sched.id, actor_id=principal.user_id)
    return _schedule_out(sched)


async def _own_schedule(db: DB, principal: Principal, schedule_id: uuid.UUID) -> ReportSchedule:
    sched = await db.get(ReportSchedule, schedule_id)
    if sched is None or (sched.owner_id != principal.user_id and not principal.is_admin):
        raise NotFoundError("Schedule not found")
    return sched


@router.put("/report-schedules/{schedule_id}")
async def update_schedule(schedule_id: uuid.UUID, body: ScheduleIn, db: DB, principal: Scheduler) -> dict[str, Any]:
    sched = await _own_schedule(db, principal, schedule_id)
    principal.filter_sites(body.site_ids or None)
    sched.name, sched.cron, sched.is_active = body.name, body.cron, body.is_active
    sched.spec_template = body.model_dump(exclude={"name", "cron", "is_active"})
    sched.next_run_at = _next_run(body.cron)
    return _schedule_out(sched)


@router.delete("/report-schedules/{schedule_id}", status_code=204)
async def delete_schedule(schedule_id: uuid.UUID, db: DB, principal: Scheduler) -> None:
    sched = await _own_schedule(db, principal, schedule_id)
    await db.delete(sched)


@router.post("/report-schedules/{schedule_id}/run", status_code=202)
async def run_schedule_now(schedule_id: uuid.UUID, db: DB, principal: Scheduler) -> dict[str, Any]:
    sched = await _own_schedule(db, principal, schedule_id)
    from app.workers.scheduling import spec_from_template

    try:
        spec = spec_from_template(sched.spec_template)
    except ValueError as exc:
        raise AppError(f"Invalid schedule template: {exc}") from exc
    report = await create_report(db, principal, spec, source="schedule", schedule_id=sched.id)
    return _report_out(report)
