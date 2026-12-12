# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/schemas/chat.py)
#   Purpose   : Validated chat/conversation API contracts (ChatRequest with page context,
#               MessageOut with sources/attachments, feedback).
#   Data flow : DF-2
#   Input     : JSON request bodies
#   Output    : validated objects / response models
#   Used by   : api/v1/chat.py, api/v1/conversations.py, services/chat.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

ID_PATTERN = r"^[A-Za-z0-9_.:\-]{1,64}$"


class ChatContext(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page: str | None = Field(default=None, max_length=120, pattern=r"^[A-Za-z0-9_./:#?=&\- ]*$")
    device_id: str | None = Field(default=None, pattern=ID_PATTERN)
    site_id: str | None = Field(default=None, pattern=ID_PATTERN)
    incident_id: str | None = Field(default=None, pattern=ID_PATTERN)


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(min_length=1, max_length=8000)
    conversation_id: uuid.UUID | None = None
    context: ChatContext | None = None
    request_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9\-]{8,64}$")


class SourceOut(BaseModel):
    ref: int
    document_id: str | None = None
    chunk_id: str | None = None
    document_title: str | None = None
    filename: str | None = None
    version: int | None = None
    issue_key: str | None = None
    issue_title: str | None = None
    section: str | None = None
    score: float | None = None
    excerpt: str | None = None


class AttachmentOut(BaseModel):
    id: uuid.UUID
    kind: str
    report_id: uuid.UUID | None
    name: str
    meta: dict[str, Any]


class MessageOut(BaseModel):
    id: uuid.UUID
    role: str
    content: str
    created_at: datetime
    intent: str | None = None
    mode: str | None = None
    status: str = "complete"
    request_id: str | None = None
    sources: list[SourceOut] = []
    attachments: list[AttachmentOut] = []
    tool_activity: list[dict[str, Any]] = []
    feedback: int | None = None


class ChatResponse(BaseModel):
    request_id: str
    conversation_id: uuid.UUID
    message: MessageOut
    reports: list[dict[str, Any]] = []


class ConversationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, max_length=255)
    context: ChatContext | None = None


class ConversationUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, min_length=1, max_length=255)
    is_archived: bool | None = None


class ConversationOut(BaseModel):
    id: uuid.UUID
    title: str
    created_at: datetime
    updated_at: datetime
    is_archived: bool
    context: dict[str, Any]
    message_count: int | None = None
    owner_email: str | None = None


class ConversationDetail(ConversationOut):
    messages: list[MessageOut]


class FeedbackIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rating: Literal[1, -1]
    comment: str = Field(default="", max_length=2000)
