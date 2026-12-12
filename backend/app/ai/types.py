# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/ai/types.py)
#   Purpose   : Provider-neutral LLM types: messages, tool calls/specs, responses, usage and the
#               usage recorder.
#   Data flow : DF-2, DF-6, DF-9
#   Input     : -
#   Output    : dataclasses
#   Used by   : ai/gateway.py, ai/mock.py, agents
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

StreamCallback = Callable[[str], Awaitable[None]]


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]

    @staticmethod
    def new(name: str, arguments: dict[str, Any]) -> ToolCall:
        return ToolCall(id=f"call_{uuid.uuid4().hex[:12]}", name=name, arguments=arguments)


@dataclass
class LLMMessage:
    role: str  # system | user | assistant | tool
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str | None = None
    name: str | None = None

    def to_openai(self) -> dict[str, Any]:
        import json

        msg: dict[str, Any] = {"role": self.role, "content": self.content}
        if self.tool_calls:
            msg["tool_calls"] = [
                {"id": tc.id, "type": "function", "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)}}
                for tc in self.tool_calls
            ]
        if self.role == "tool":
            msg["tool_call_id"] = self.tool_call_id
            if self.name:
                msg["name"] = self.name
        return msg


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass
class LLMResponse:
    content: str
    tool_calls: list[ToolCall]
    usage: Usage
    provider: str
    model: str
    finish_reason: str | None = None
    latency_ms: float = 0.0
    parsed: Any = None


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]

    def to_openai(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {"name": self.name, "description": self.description, "parameters": self.parameters},
        }


@dataclass
class UsageRecord:
    provider: str
    model: str
    purpose: str
    usage: Usage
    latency_ms: float
    status: str = "success"
    error: str | None = None
    cost_usd: float | None = None


class UsageRecorder:
    """Collects LLM usage within one request/job; persisted by the caller."""

    def __init__(self) -> None:
        self.records: list[UsageRecord] = []

    def add(self, record: UsageRecord) -> None:
        self.records.append(record)

    @property
    def total_tokens(self) -> int:
        return sum(r.usage.total_tokens for r in self.records)
