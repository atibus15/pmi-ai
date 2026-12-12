# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/services/usage.py)
#   Purpose   : Persists collected LLM usage records (tokens, latency, cost) to ai_usage_logs.
#   Data flow : DF-9
#   Input     : UsageRecorder
#   Output    : ai_usage_logs rows
#   Used by   : services/chat.py, reporting/service.py, api/v1/admin.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.types import UsageRecorder
from app.models import AiUsageLog


async def persist_usage(db: AsyncSession, recorder: UsageRecorder, *, user_id: uuid.UUID | None, request_id: str | None) -> None:
    for r in recorder.records:
        db.add(
            AiUsageLog(
                request_id=request_id,
                user_id=user_id,
                provider=r.provider,
                model=r.model,
                purpose=r.purpose,
                prompt_tokens=r.usage.prompt_tokens,
                completion_tokens=r.usage.completion_tokens,
                total_tokens=r.usage.total_tokens,
                latency_ms=r.latency_ms,
                cost_usd=r.cost_usd,
                status=r.status,
                error=r.error,
            )
        )
    recorder.records.clear()
