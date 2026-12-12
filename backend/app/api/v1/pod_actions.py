# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/api/v1/pod_actions.py)
#   Purpose   : Executes a Pod action button (one or several Pods) after user confirmation.
#   Data flow : DF-3 (Pod actions)
#   Input     : attachment id + {"confirm": true, "pods": [optional ticked subset]}
#   Output    : updated action attachment
#   Used by   : chat widget (via Rails /ai/pod-actions/... or directly)
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import DB, CurrentUser, client_ip
from app.services import pod_actions

router = APIRouter(tags=["pod-actions"])


class PodActionExecuteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Explicit confirmation from the UI dialog; the Pod and function come from the stored action.
    confirm: Literal[True]
    # For an action offered on several Pods: the ticked Pods (must be a subset of the stored ones).
    pods: list[Literal["1A", "1B", "2A", "2B", "3A", "3B"]] | None = Field(default=None, min_length=1, max_length=6)


@router.post("/pod-actions/{attachment_id}/execute")
async def execute_pod_action(
    attachment_id: uuid.UUID, body: PodActionExecuteIn, request: Request, db: DB, principal: CurrentUser
) -> dict[str, Any]:
    att = await pod_actions.execute(db, principal, attachment_id, ip=client_ip(request),
                                     pods=list(body.pods) if body.pods else None)
    return {"id": str(att.id), "kind": att.kind, "name": att.name, "message_id": str(att.message_id), **(att.meta or {})}
