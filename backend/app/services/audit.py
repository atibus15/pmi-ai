# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/services/audit.py)
#   Purpose   : Writes redacted audit log entries for security-relevant actions.
#   Data flow : DF-9
#   Input     : action, actor, resource, details
#   Output    : audit_logs rows
#   Used by   : API routers, services/chat.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger, request_id_var
from app.models import AuditLog
from app.security.redaction import redact_mapping

log = get_logger("audit")


async def audit(
    db: AsyncSession,
    *,
    action: str,
    resource_type: str,
    resource_id: str | uuid.UUID | None = None,
    actor_id: uuid.UUID | None = None,
    outcome: str = "success",
    details: dict[str, Any] | None = None,
    ip_address: str | None = None,
) -> None:
    safe_details = redact_mapping(details or {})
    db.add(
        AuditLog(
            actor_id=actor_id,
            action=action,
            resource_type=resource_type,
            resource_id=str(resource_id) if resource_id else None,
            request_id=request_id_var.get(),
            ip_address=ip_address,
            outcome=outcome,
            details=safe_details,
        )
    )
    log.info("audit", action=action, resource_type=resource_type, resource_id=str(resource_id), outcome=outcome)
