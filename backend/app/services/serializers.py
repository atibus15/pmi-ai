# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/services/serializers.py)
#   Purpose   : Converts ORM messages/reports into API response shapes (incl. live report status
#               for attachments).
#   Data flow : DF-2, DF-6
#   Input     : Message/Report rows
#   Output    : MessageOut / dicts
#   Used by   : api/v1/chat.py, api/v1/conversations.py, api/v1/reports.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Feedback, Message, Report
from app.schemas.chat import AttachmentOut, MessageOut, SourceOut


def report_brief(report: Report) -> dict[str, Any]:
    return {
        "report_id": str(report.id),
        "title": report.title,
        "status": report.status,
        "progress": report.progress,
        "progress_message": report.progress_message,
        "files": [
            {"file_id": str(f.id), "format": f.format, "filename": f.filename, "size_bytes": f.size_bytes,
             "download_url": f"/api/v1/reports/{report.id}/files/{f.id}/download"}
            for f in report.files
        ],
    }


async def message_out(db: AsyncSession, msg: Message, *, user_id: uuid.UUID | None = None) -> MessageOut:
    attachments = []
    for a in msg.attachments:
        meta = dict(a.meta or {})
        if a.report_id:
            report = await db.get(Report, a.report_id)
            if report is not None:
                meta.update(report_brief(report))
        attachments.append(AttachmentOut(id=a.id, kind=a.kind, report_id=a.report_id, name=a.name, meta=meta))
    feedback = None
    if user_id is not None and msg.role == "assistant":
        fb = (
            await db.execute(select(Feedback).where(Feedback.message_id == msg.id, Feedback.user_id == user_id))
        ).scalars().first()
        feedback = fb.rating if fb else None
    return MessageOut(
        id=msg.id,
        role=msg.role,
        content=msg.content,
        created_at=msg.created_at,
        intent=msg.intent,
        mode=msg.mode,
        status=msg.status,
        request_id=msg.request_id,
        sources=[
            SourceOut(ref=s.ref, document_id=str(s.document_id) if s.document_id else None,
                      chunk_id=str(s.chunk_id) if s.chunk_id else None, document_title=s.title,
                      filename=(s.meta or {}).get("filename"), version=(s.meta or {}).get("version"),
                      issue_key=s.issue_key, issue_title=s.title, section=(s.meta or {}).get("section"),
                      score=s.score, excerpt=s.excerpt[:400])
            for s in sorted(msg.sources, key=lambda x: x.ref)
        ],
        attachments=attachments,
        tool_activity=msg.tool_activity or [],
        feedback=feedback,
    )
