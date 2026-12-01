from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from app.agents.intents import rule_classify
from app.ai.mock import MockLLM, compose_answer
from app.ai.types import LLMMessage, ToolSpec
from app.reporting.spec import ReportSpec, ReportType, heuristic_report_spec


@pytest.mark.parametrize("text,intent", [
    ("Generate a weekly operations report as PDF", "report"),
    ("export incidents to excel", "report"),
    ("How do I fix error E-1042?", "support"),
    ("what does error code E-2001 mean", "support"),
    ("Why is DEV-0006 offline?", "diagnostics"),
    ("diagnose device DEV-0002", "diagnostics"),
    ("Which devices are offline?", "operations"),
    ("show incident statistics for SITE-01", "operations"),
    ("hello", "general"),
])
def test_rule_classifier(text: str, intent: str) -> None:
    assert rule_classify(text).intent == intent


def test_context_device_makes_this_device_diagnostics() -> None:
    assert rule_classify("why is this device showing an error?", context_device="DEV-0006").intent == "diagnostics"


def test_report_spec_heuristics() -> None:
    today = datetime.now(UTC).date()
    spec = heuristic_report_spec("Create an SLA compliance report for SITE-02 last month as excel with 99.5% SLA")
    assert spec.report_type == ReportType.SLA_COMPLIANCE
    assert spec.site_ids == ["SITE-02"]
    assert spec.formats == ["xlsx"]
    assert spec.sla_target == 99.5
    first_this = today.replace(day=1)
    assert spec.period_end == first_this - timedelta(days=1)
    spec = heuristic_report_spec("daily report for yesterday")
    assert spec.report_type == ReportType.OPERATIONS_DAILY and spec.period_start == spec.period_end == today - timedelta(days=1)
    spec = heuristic_report_spec("incident analysis for the last 14 days pdf and html")
    assert spec.report_type == ReportType.INCIDENT_ANALYSIS and spec.days == 14 and spec.formats == ["pdf", "html"]


def test_report_spec_validation() -> None:
    today = datetime.now(UTC).date()
    with pytest.raises(ValidationError):
        ReportSpec(period_start=today, period_end=today - timedelta(days=1))
    with pytest.raises(ValidationError):
        ReportSpec(period_start=today - timedelta(days=500), period_end=today)
    with pytest.raises(ValidationError):
        ReportSpec(period_start=today - timedelta(days=2), period_end=today, site_ids=["SITE-01; DROP TABLE"])
    clipped = ReportSpec(period_start=today - timedelta(days=2), period_end=today + timedelta(days=5))
    assert clipped.period_end == today


async def test_mock_llm_plans_tools_and_respects_available_set() -> None:
    llm = MockLLM(stream_delay=0)
    tools = [ToolSpec(n, "", {"type": "object"}) for n in ("get_device_status", "get_device_logs", "get_device_metrics")]
    resp = await llm.complete([LLMMessage("user", "diagnose DEV-0006")], purpose="agent", tools=tools,
                              hints={"intent": "diagnostics", "text": "diagnose DEV-0006"})
    assert [c.name for c in resp.tool_calls] == ["get_device_status", "get_device_logs", "get_device_metrics"]
    resp = await llm.complete([LLMMessage("user", "which devices are offline")], purpose="agent",
                              tools=tools[:1], hints={"intent": "operations", "text": "which devices are offline"})
    assert resp.tool_calls == []  # get_offline_devices not available -> never called
    assert resp.usage.total_tokens > 0


async def test_mock_llm_streams() -> None:
    chunks: list[str] = []

    async def cb(d: str) -> None:
        chunks.append(d)

    resp = await MockLLM(stream_delay=0).complete([LLMMessage("user", "hi")], purpose="answer", stream_cb=cb,
                                                  hints={"intent": "general"})
    assert "".join(chunks) == resp.content and len(chunks) > 5


def test_compose_answer_cites_and_never_invents() -> None:
    src = {"ref": 1, "issue_key": "KB-1042", "issue_title": "Display controller timeout", "document_title": "d",
           "content": "ISSUE_ID: KB-1042\n\nSYMPTOMS:\nblank\n\nRESOLUTION:\n1. Reseat cable\n\nVERIFICATION:\nHeartbeat ok"}
    text = compose_answer({"intent": "support", "sources": [src]})
    assert "[S1]" in text and "Reseat cable" in text and "Heartbeat ok" in text
    none = compose_answer({"intent": "support", "sources": []})
    assert "No documented resolution found" in none and "not from PMIJ documentation" in none
