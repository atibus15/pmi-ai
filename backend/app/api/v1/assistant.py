# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/api/v1/assistant.py)
#   Purpose   : Widget configuration: welcome text, permission-filtered suggested questions,
#               branding.
#   Data flow : DF-2
#   Input     : Principal
#   Output    : assistant config JSON
#   Used by   : chat widget, admin assistant
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from sqlalchemy import select

from app.api.deps import DB, CurrentUser
from app.models import SystemSetting

router = APIRouter(tags=["assistant"])

DEFAULT_QUESTIONS = [
    "Which devices are offline right now?",
    "How do I resolve error E-1042?",
    "Diagnose device DEV-0006",
    "Show incident statistics for the last 30 days",
    "Generate a weekly operations report as PDF and Excel",
]


@router.get("/assistant/config")
async def assistant_config(db: DB, principal: CurrentUser) -> dict[str, Any]:
    rows = {s.key: s.value.get("v") for s in (await db.execute(select(SystemSetting).where(SystemSetting.key.like("assistant.%")))).scalars()}
    questions = rows.get("assistant.suggested_questions") or DEFAULT_QUESTIONS
    if not principal.has("reports:create"):
        questions = [q for q in questions if "report" not in q.lower()]
    if not principal.has("cms:read"):
        questions = [q for q in questions if not any(w in q.lower() for w in ("device", "incident", "offline"))]
    return {
        "welcome_message": rows.get("assistant.welcome_message")
        or "Hi! Ask me about devices, incidents, known issues or reports.",
        "suggested_questions": questions,
        "branding": rows.get("assistant.branding") or {"title": "PMIJ AI Assistant", "primary": "#0F766E", "secondary": "#132B40"},
        "user": {"display_name": principal.display_name, "permissions": sorted(principal.permissions)},
    }
