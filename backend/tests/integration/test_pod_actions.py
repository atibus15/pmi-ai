# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/tests/integration/test_pod_actions.py)
#   Purpose   : POST /pod-actions/{id}/execute: confirmation required, pod:control permission,
#               conversation ownership, single execution, failure recording and audit log.
#   Data flow : tests for DF-3 (Pod actions)
#   Input     : ASGI client + fake KNX MCP client
#   Output    : assertions
#   Used by   : pytest (make test)
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy import select

from app.mcp.client import McpToolError
from tests.conftest import auth

pytestmark = pytest.mark.integration


class FakeKnx:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any], str]] = []
        self.fail: McpToolError | None = None

    async def call_tool(self, name: str, arguments: dict[str, Any], principal: Any) -> dict[str, Any]:
        self.calls.append((name, arguments, str(principal.user_id)))
        if self.fail:
            raise self.fail
        return {"data": {"pod": arguments["pod"], "function": arguments["function"], "status": "sent", "dry_run": False},
                "meta": {"source": "knx"}}


@pytest.fixture
def fake_knx(monkeypatch: pytest.MonkeyPatch) -> FakeKnx:
    from app.core.config import get_settings
    from app.services import pod_actions

    fake = FakeKnx()
    monkeypatch.setattr(get_settings(), "knx_mcp_enabled", True)
    monkeypatch.setattr(pod_actions, "get_knx_client", lambda: fake)
    return fake


async def _action_for(email: str, function: str = "restart_pc", pod: str = "1A", **extra: Any) -> uuid.UUID:
    from app.core.db import session_scope
    from app.models import Conversation, Message, MessageAttachment, User

    async with session_scope() as db:
        user = (await db.execute(select(User).where(User.email == email))).scalar_one()
        conv = Conversation(user_id=user.id, title="Pod action test", context={})
        db.add(conv)
        await db.flush()
        msg = Message(conversation_id=conv.id, role="assistant", content="Restart the station.")
        db.add(msg)
        await db.flush()
        att = MessageAttachment(message_id=msg.id, kind="pod_action", name=f"Restart PC on Pod {pod}",
                                meta={"pod": pod, "function": function, "label": "Restart PC", "status": "available", **extra})
        db.add(att)
        await db.flush()
        return att.id


async def test_confirmed_action_runs_once_and_is_audited(app_client, tokens, fake_knx) -> None:
    att_id = await _action_for("t.support@pmij.test")
    url = f"/api/v1/pod-actions/{att_id}/execute"

    r = await app_client.post(url, json={}, headers=auth(tokens["support"]))
    assert r.status_code == 422 and not fake_knx.calls  # confirmation is mandatory

    r = await app_client.post(url, json={"confirm": True}, headers=auth(tokens["support"]))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "sent" and body["pod"] == "1A" and body["function"] == "restart_pc"
    assert fake_knx.calls == [("pod_action", {"pod": "1A", "function": "restart_pc"}, fake_knx.calls[0][2])]

    r = await app_client.post(url, json={"confirm": True}, headers=auth(tokens["support"]))
    assert r.status_code == 409 and len(fake_knx.calls) == 1  # never resent from the same button

    from app.core.db import session_scope
    from app.models import AuditLog

    async with session_scope() as db:
        rows = (await db.execute(select(AuditLog).where(AuditLog.action == "pod.action"))).scalars().all()
    assert any(row.details.get("attachment_id") == str(att_id) and row.outcome == "success" for row in rows)


async def test_volume_button_can_be_pressed_again(app_client, tokens, fake_knx) -> None:
    att_id = await _action_for("t.support@pmij.test", function="volume_up", pod="2A", repeatable=True)
    url = f"/api/v1/pod-actions/{att_id}/execute"
    for _ in range(3):
        r = await app_client.post(url, json={"confirm": True}, headers=auth(tokens["support"]))
        assert r.status_code == 200 and r.json()["status"] == "sent"
    assert [c[1] for c in fake_knx.calls] == [{"pod": "2A", "function": "volume_up"}] * 3
    fake_knx.fail = McpToolError("rate_limited: volume_up was sent to Pod 2A 1s ago; wait 2s", code="rate_limited")
    r = await app_client.post(url, json={"confirm": True}, headers=auth(tokens["support"]))
    body = r.json()
    assert body["status"] == "failed" and body["message"] is None and "Sent too recently" in body["error"]


async def test_one_button_for_several_pods_sends_to_the_ticked_pods(app_client, tokens, fake_knx) -> None:
    att_id = await _action_for("t.support@pmij.test", pod=None, pods=["1A", "2A", "3B"], results={})
    url = f"/api/v1/pod-actions/{att_id}/execute"
    hdr = auth(tokens["support"])
    # Only Pods stored on the action may be chosen.
    r = await app_client.post(url, json={"confirm": True, "pods": ["1B"]}, headers=hdr)
    assert r.status_code == 409 and not fake_knx.calls
    r = await app_client.post(url, json={"confirm": True, "pods": ["4A"]}, headers=hdr)
    assert r.status_code == 422 and not fake_knx.calls

    r = await app_client.post(url, json={"confirm": True, "pods": ["3B", "1A"]}, headers=hdr)
    body = r.json()
    assert r.status_code == 200 and body["status"] == "partial"
    assert [c[1]["pod"] for c in fake_knx.calls] == ["1A", "3B"]
    assert body["results"]["1A"]["status"] == "sent" and "2A" not in body["results"]

    # Pressing again sends only to the Pods not done yet; a failure is recorded per Pod.
    fake_knx.fail = McpToolError("unavailable: down", code="unavailable")
    r = await app_client.post(url, json={"confirm": True}, headers=hdr)
    body = r.json()
    assert body["status"] == "failed" and body["results"]["2A"]["error_code"] == "unavailable"
    assert [c[1]["pod"] for c in fake_knx.calls] == ["1A", "3B", "2A"]
    fake_knx.fail = None
    r = await app_client.post(url, json={"confirm": True}, headers=hdr)
    assert r.json()["status"] == "sent" and [c[1]["pod"] for c in fake_knx.calls][-1] == "2A"
    r = await app_client.post(url, json={"confirm": True}, headers=hdr)
    assert r.status_code == 409 and len(fake_knx.calls) == 4  # every Pod done: never resent

    from app.core.db import session_scope
    from app.models import AuditLog

    async with session_scope() as db:
        rows = (await db.execute(select(AuditLog).where(AuditLog.action == "pod.action"))).scalars().all()
    audited = sorted(row.resource_id for row in rows if row.details.get("attachment_id") == str(att_id))
    assert audited == ["1A", "2A", "2A", "3B"]  # one audit entry per Pod and attempt


async def test_body_cannot_override_pod_or_function(app_client, tokens, fake_knx) -> None:
    att_id = await _action_for("t.support@pmij.test", function="reload_app", pod="2B")
    r = await app_client.post(f"/api/v1/pod-actions/{att_id}/execute",
                              json={"confirm": True, "pod": "3A", "function": "restart_pc"}, headers=auth(tokens["support"]))
    assert r.status_code == 422 and not fake_knx.calls


async def test_permission_and_ownership_are_enforced(app_client, tokens, fake_knx) -> None:
    # viewer lacks pod:control
    viewer_att = await _action_for("t.viewer@pmij.test")
    r = await app_client.post(f"/api/v1/pod-actions/{viewer_att}/execute", json={"confirm": True}, headers=auth(tokens["viewer"]))
    assert r.status_code == 403
    # admin has pod:control but does not own the support user's conversation
    support_att = await _action_for("t.support@pmij.test")
    r = await app_client.post(f"/api/v1/pod-actions/{support_att}/execute", json={"confirm": True}, headers=auth(tokens["admin"]))
    assert r.status_code == 404
    assert not fake_knx.calls


async def test_failure_is_recorded_and_can_be_retried(app_client, tokens, fake_knx) -> None:
    att_id = await _action_for("t.support@pmij.test", function="reload_app")
    url = f"/api/v1/pod-actions/{att_id}/execute"
    fake_knx.fail = McpToolError("not_configured: KNX_API_BASE_URL is not configured", code="not_configured")
    r = await app_client.post(url, json={"confirm": True}, headers=auth(tokens["support"]))
    assert r.status_code == 200 and r.json()["status"] == "failed" and r.json()["error_code"] == "not_configured"
    fake_knx.fail = None
    r = await app_client.post(url, json={"confirm": True}, headers=auth(tokens["support"]))
    assert r.json()["status"] == "sent" and len(fake_knx.calls) == 2


async def test_open_actions_lists_unused_buttons_until_sent(app_client, tokens, fake_knx) -> None:
    from app.core.db import session_scope
    from app.models import Message, MessageAttachment
    from app.services import pod_actions

    att_id = await _action_for("t.support@pmij.test")
    async with session_scope() as db:
        conv_id = (await db.execute(select(Message.conversation_id).join(MessageAttachment)
                                    .where(MessageAttachment.id == att_id))).scalar_one()
        assert await pod_actions.open_actions(db, conv_id, "1A") == ["Restart PC on Pod 1A"]
        assert await pod_actions.open_actions(db, conv_id, "2B") == []  # conversation moved to another Pod
        assert await pod_actions.open_actions(db, conv_id, None) == []
    r = await app_client.post(f"/api/v1/pod-actions/{att_id}/execute", json={"confirm": True}, headers=auth(tokens["support"]))
    assert r.json()["status"] == "sent"
    async with session_scope() as db:
        assert await pod_actions.open_actions(db, conv_id, "1A") == []


async def test_disabled_returns_not_found(app_client, tokens, monkeypatch) -> None:
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "knx_mcp_enabled", False)
    att_id = await _action_for("t.support@pmij.test")
    r = await app_client.post(f"/api/v1/pod-actions/{att_id}/execute", json={"confirm": True}, headers=auth(tokens["support"]))
    assert r.status_code == 404
