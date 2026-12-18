# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/workers/scheduling.py)
#   Purpose   : Cron schedule dispatch (creates reports as the schedule owner) and data retention
#               (reports, conversations, audit logs).
#   Data flow : DF-7
#   Input     : report_schedules, retention settings
#   Output    : new reports, deleted expired data
#   Used by   : workers/tasks.py, api/v1/reports.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Report schedules (cron, UTC) and data retention."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from croniter import croniter
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.storage import ObjectStorage
from app.models import AuditLog, Conversation, Report, ReportSchedule, ReportSnapshot, SystemSetting
from app.reporting.spec import ReportSpec, ReportType

log = get_logger(__name__)


def spec_from_template(template: dict[str, Any], *, now: datetime | None = None) -> ReportSpec:
    today = (now or datetime.now(UTC)).date()
    days = int(template.get("period_days", 7))
    return ReportSpec(
        report_type=ReportType(template["report_type"]),
        period_start=today - timedelta(days=days),
        period_end=today - timedelta(days=1),
        site_ids=template.get("site_ids", []),
        formats=template.get("formats", ["pdf", "xlsx"]),
        sla_target=float(template.get("sla_target", get_settings().report_default_sla_target)),
        charts=template.get("charts", []),
    )


async def dispatch_due_schedules(db: AsyncSession) -> list[str]:
    from app.reporting.service import create_report, principal_for_user

    now = datetime.now(UTC)
    due = (
        await db.execute(
            select(ReportSchedule)
            .where(ReportSchedule.is_active.is_(True), ReportSchedule.next_run_at <= now)
            .with_for_update(skip_locked=True)
        )
    ).scalars().all()
    created: list[str] = []
    for sched in due:
        sched.last_run_at = now
        sched.next_run_at = croniter(sched.cron, now).get_next(datetime)
        try:
            principal = await principal_for_user(db, sched.owner_id)
            report = await create_report(db, principal, spec_from_template(sched.spec_template, now=now),
                                         source="schedule", schedule_id=sched.id)
            created.append(str(report.id))
        except Exception as exc:
            log.error("schedule_dispatch_failed", schedule_id=str(sched.id), error=str(exc))
    return created


async def _setting(db: AsyncSession, key: str, default: int) -> int:
    row = await db.get(SystemSetting, key)
    value = row.value.get("v") if row else None
    return int(value) if isinstance(value, int) else default


async def apply_retention(db: AsyncSession, storage: ObjectStorage) -> dict[str, int]:
    s = get_settings()
    now = datetime.now(UTC)
    report_days = await _setting(db, "retention.reports_days", s.report_retention_days)
    conv_days = await _setting(db, "retention.conversations_days", s.conversation_retention_days)
    audit_days = await _setting(db, "retention.audit_days", s.audit_retention_days)

    expired = (
        await db.execute(select(Report).where(
            (Report.expires_at < now) | (Report.created_at < now - timedelta(days=report_days))))
    ).scalars().all()
    for report in expired:
        keys = [f.storage_key for f in report.files]
        keys += [sn.storage_key for sn in (await db.execute(select(ReportSnapshot).where(ReportSnapshot.report_id == report.id))).scalars()]
        for key in keys:
            try:
                await storage.adelete(s.s3_bucket_reports, key)
            except Exception:
                continue
        await db.delete(report)
    conv = await db.execute(delete(Conversation).where(
        (Conversation.updated_at < now - timedelta(days=conv_days)) | (Conversation.deleted_at < now - timedelta(days=30))))
    aud = await db.execute(delete(AuditLog).where(AuditLog.created_at < now - timedelta(days=audit_days)))
    result = {"reports": len(expired), "conversations": conv.rowcount or 0, "audit_logs": aud.rowcount or 0}  # type: ignore[attr-defined]
    log.info("retention_applied", **result)
    return result
